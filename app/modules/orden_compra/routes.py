import datetime
import io
import json
import pandas as pd
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, send_file, session
from app.extensions import db
from app.shared.models import Crop, Product, Litraje, CropStateRecord, Rotation, Requisition, RequisitionItem, FumigationOrder, AdditionalApplication
from app.modules.fumigacion.services.calculation_engine import CalculationEngine
from app.modules.fumigacion.services.requisition_service import RequisitionService
from app.shared.utils import get_local_now, format_product_amount, format_age, get_week_difference
from app.shared.audit import record_audit
from app.modules.auth.routes import login_required, permission_required

orden_compra_bp = Blueprint('orden_compra', __name__)

@orden_compra_bp.route('/', methods=['GET', 'POST'])
@login_required
@permission_required('orden_compra')
def index():
    now = datetime.datetime.now()
    adv_date = now.date() + datetime.timedelta(weeks=2)
    adv_iso_y, adv_iso_w, _ = adv_date.isocalendar()
    default_week = f"{adv_iso_y}-{adv_iso_w:02d}"

    # Get selected week from form POST or query string
    if request.method == 'POST':
        selected_week = request.form.get('week', default_week).strip()
    else:
        selected_week = request.args.get('week', default_week).strip()

    # Find active rotation for this week (excluding ELIMINADA, NO_EJECUTADA y CANCELADA)
    rotation = Rotation.query.filter(
        Rotation.week == selected_week,
        ~Rotation.status.in_(['ELIMINADA', 'NO_EJECUTADA', 'CANCELADA'])
    ).order_by(
        db.case((Rotation.status == 'APROBADA', 1), else_=2),
        Rotation.version.desc()
    ).first()

    # Calculate Cut-Off Week (Selected Week - 2 weeks) for 15-day advance purchase
    try:
        parts = selected_week.split('-')
        sel_y = int(parts[0])
        sel_w = int(parts[1])
        cut_w = sel_w - 2
        cut_y = sel_y
        if cut_w <= 0:
            cut_w += 52
            cut_y -= 1
        cutoff_week = f"{cut_y}-{cut_w:02d}"
    except Exception:
        cutoff_week = selected_week

    # Find latest available crop state week in system (from highest field event / uploaded Excel)
    max_ev = db.session.execute(db.text("SELECT MAX(semana_campo) FROM fact_eventos_cultivo WHERE estado_evento = 'ACTIVO';")).scalar()
    if max_ev:
        s_ev = str(max_ev)
        if s_ev.isdigit() and len(s_ev) == 4:
            latest_available_week = f"20{s_ev[:2]}-{s_ev[2:]}"
        else:
            latest_available_week = s_ev
    else:
        latest_available_week = '2026-39'

    # Get bed configuration from rotation review data or calculate
    bed_configuration = []
    if rotation and rotation.review_data_by_round_json:
        try:
            r_data = json.loads(rotation.review_data_by_round_json)
            if r_data:
                # Use the first round's reviewed data or latest
                first_key = list(r_data.keys())[0]
                bed_configuration = r_data[first_key]
        except Exception:
            bed_configuration = []
    elif rotation and rotation.review_data_json:
        try:
            bed_configuration = json.loads(rotation.review_data_json)
        except Exception:
            bed_configuration = []

    if not bed_configuration and rotation and rotation.rounds:
        try:
            first_round = rotation.rounds[0]
            calc = CalculationEngine.calculate_round(first_round)
            bed_configuration = calc.get('segments', [])
        except Exception:
            bed_configuration = []

    # Sincronizar o recuperar requisición de la semana (Fumigación + Trichos/Sólidos/Presiembras + Adicionales)
    # Si la orden ya está APROBADA, generate_or_update_forecast la conserva 100% inmutable.
    requisition = None
    if rotation:
        requisition = RequisitionService.generate_or_update_forecast(rotation.id)
    else:
        existing_req = Requisition.query.filter_by(week=selected_week).order_by(
            db.case((Requisition.status == 'APROBADO', 1), (Requisition.status == 'APROBADA', 1), else_=2),
            Requisition.id.asc()
        ).first()
        ext_check = RequisitionService._collect_external_program_demands(selected_week)
        has_add_apps = AdditionalApplication.query.filter_by(week=selected_week).first() is not None
        if existing_req or ext_check.get('planned_totals') or has_add_apps:
            requisition = RequisitionService.generate_or_update_forecast(rotation_id=None, week=selected_week)

    # Calculate summary per variety / crop (Base from bed configuration)
    variety_summary = {}
    base_standard_beds_sum = 0.0
    base_liters_sum = 0.0
    if bed_configuration:
        for seg in bed_configuration:
            if isinstance(seg, dict):
                crop = (seg.get('crop_name') or 'SIN CULTIVO').strip()
                std_beds = float(seg.get('standard_beds', 0) or 0)
                liters_bed = float(seg.get('liters_per_bed', 0) or 0)
                stage = (seg.get('phenological_stage') or 'VEGETATIVO').strip().upper()
                base_standard_beds_sum += std_beds
                base_liters_sum += (std_beds * liters_bed)

                if crop not in variety_summary:
                    variety_summary[crop] = {
                        'crop_name': crop,
                        'base_std_beds': 0.0,
                        'budget_std_beds': 0.0,
                        'total_std_beds': 0.0,
                        'veg_std_beds': 0.0,
                        'prod_std_beds': 0.0,
                        'base_liters': 0.0,
                        'budget_liters': 0.0,
                        'total_liters': 0.0,
                        'segments_count': 0
                    }
                variety_summary[crop]['base_std_beds'] += std_beds
                variety_summary[crop]['total_std_beds'] += std_beds
                if stage == 'VEGETATIVO':
                    variety_summary[crop]['veg_std_beds'] += std_beds
                else:
                    variety_summary[crop]['prod_std_beds'] += std_beds
                variety_summary[crop]['base_liters'] += (std_beds * liters_bed)
                variety_summary[crop]['total_liters'] += (std_beds * liters_bed)
                variety_summary[crop]['segments_count'] += 1

    # Include budget adjustments into variety summary
    budget_standard_beds_sum = 0.0
    budget_liters_sum = 0.0
    if requisition and requisition.budget_adjustments_json:
        try:
            budget_adjs = json.loads(requisition.budget_adjustments_json)
            for adj in budget_adjs:
                crop = (adj.get('crop_name') or 'SIN CULTIVO').strip()
                try:
                    beds = float(adj.get('beds', 0) or 0)
                except (ValueError, TypeError):
                    beds = 0.0
                age = int(adj.get('age', 2) or 2)
                stage = (adj.get('stage') or 'VEGETATIVO').strip().upper()
                
                # Liters per bed: custom if given, otherwise 3.0 L for VEG, 7.0 L for PROD, 5.0 L fallback
                liters_bed = None
                if adj.get('liters_per_bed'):
                    try:
                        liters_bed = float(adj.get('liters_per_bed'))
                    except (ValueError, TypeError):
                        liters_bed = None
                
                if not liters_bed or liters_bed <= 0:
                    lit_calc, found = CalculationEngine.get_liters_per_bed(crop, age)
                    if found and lit_calc > 0:
                        liters_bed = lit_calc
                    else:
                        if 'VEG' in stage or (age is not None and float(age) < 10):
                            liters_bed = 3.0
                        elif 'PROD' in stage:
                            liters_bed = 7.0
                        else:
                            liters_bed = 5.0
                
                adj['liters_per_bed'] = liters_bed

                # Count matching rounds for this crop
                rounds_count = 0
                if rotation:
                    for r in rotation.rounds:
                        if any(it.crop_name.strip().upper() == crop.upper() for it in r.items):
                            rounds_count += 1
                if rounds_count == 0:
                    rounds_count = 1

                add_liters = beds * liters_bed * rounds_count
                adj['total_liters'] = add_liters

                budget_standard_beds_sum += beds
                budget_liters_sum += add_liters

                if crop not in variety_summary:
                    variety_summary[crop] = {
                        'crop_name': crop,
                        'base_std_beds': 0.0,
                        'budget_std_beds': 0.0,
                        'total_std_beds': 0.0,
                        'veg_std_beds': 0.0,
                        'prod_std_beds': 0.0,
                        'base_liters': 0.0,
                        'budget_liters': 0.0,
                        'total_liters': 0.0,
                        'segments_count': 0
                    }
                variety_summary[crop]['budget_std_beds'] += beds
                variety_summary[crop]['total_std_beds'] += beds
                if stage == 'VEGETATIVO':
                    variety_summary[crop]['veg_std_beds'] += beds
                else:
                    variety_summary[crop]['prod_std_beds'] += beds
                variety_summary[crop]['budget_liters'] += add_liters
                variety_summary[crop]['total_liters'] += add_liters
        except Exception:
            budget_adjs = []
    else:
        budget_adjs = []

    total_standard_beds_sum = base_standard_beds_sum + budget_standard_beds_sum
    total_liters_sum = base_liters_sum + budget_liters_sum
    variety_summary_list = sorted(variety_summary.values(), key=lambda x: x['crop_name'])

    # Calculate real executed beds summary per crop / variety from official Fumigation Orders of this week
    variety_real_summary = {}
    real_std_beds_sum = 0.0
    real_liters_sum = 0.0
    real_segments_count = 0
    all_rot_ids = [r[0] for r in db.session.query(Rotation.id).filter(
        Rotation.week == selected_week,
        ~Rotation.status.in_(['ELIMINADA', 'NO_EJECUTADA', 'CANCELADA'])
    ).all()]
    if all_rot_ids:
        orders_for_week = FumigationOrder.query.options(
            db.selectinload(FumigationOrder.details)
        ).filter(FumigationOrder.rotation_id.in_(all_rot_ids)).all()
        for ord in orders_for_week:
            seen_blocks_for_order = set()
            for d in ord.details:
                crop = (d.crop_name or 'SIN ESPECIFICAR').strip()
                # Deduplicate block segment in the same order so multi-products don't duplicate bed counts
                blk_key = (ord.id, d.block_name, d.suffix, d.bed_range)
                if blk_key not in seen_blocks_for_order:
                    seen_blocks_for_order.add(blk_key)
                    s_beds = float(d.standard_beds or 0.0)
                    l_mix = float(d.total_liters or 0.0)
                    real_std_beds_sum += s_beds
                    real_liters_sum += l_mix
                    real_segments_count += 1

                    if crop not in variety_real_summary:
                        variety_real_summary[crop] = {
                            'crop_name': crop,
                            'total_std_beds': 0.0,
                            'veg_std_beds': 0.0,
                            'prod_std_beds': 0.0,
                            'total_liters': 0.0,
                            'segments_count': 0,
                            'orders_set': set()
                        }
                    variety_real_summary[crop]['total_std_beds'] += s_beds
                    variety_real_summary[crop]['total_liters'] += l_mix
                    variety_real_summary[crop]['segments_count'] += 1
                    variety_real_summary[crop]['orders_set'].add(ord.order_number)

                    stg = (d.phenological_stage or 'VEGETATIVO').strip().upper()
                    if 'VEG' in stg:
                        variety_real_summary[crop]['veg_std_beds'] += s_beds
                    else:
                        variety_real_summary[crop]['prod_std_beds'] += s_beds

    for v in variety_real_summary.values():
        v['orders_count'] = len(v.pop('orders_set', []))

    variety_real_summary_list = sorted(variety_real_summary.values(), key=lambda x: x['crop_name'])

    # Convert to dicts for JSON serialization
    active_crops = [{'id': c.id, 'name': c.name} for c in Crop.query.filter_by(is_active=True).order_by(Crop.name.asc()).all()]
    active_products = [
        {
            'id': p.id,
            'code': p.code,
            'name': p.commercial_name or p.code,
            'unit': p.unit or 'CC',
            'dose_fumigation': p.dose_fumigation or 0.0,
            'dose_drench': p.dose_drench or 0.0,
            'pest': p.pest or ''
        }
        for p in Product.query.filter_by(is_active=True).order_by(Product.commercial_name.asc()).all()
    ]

    # Compras de Productos Adicionales cargados para la semana seleccionada
    additional_products = AdditionalApplication.query.filter_by(week=selected_week).order_by(AdditionalApplication.created_at.desc(), AdditionalApplication.id.desc()).all()
    add_prod_beds_sum = sum(float(a.standard_beds or 0.0) for a in additional_products)
    add_prod_liters_sum = sum(float(a.total_liters or 0.0) for a in additional_products)
    add_prod_items_count = len(additional_products)

    # Block map - using matched or latest week (supporting both YYWW e.g. 2640 and YYYY-WW e.g. 2026-40)
    def _normalizar_sem(w_val):
        if not w_val:
            return ""
        s = str(w_val).strip().replace('-', '')
        if s.startswith('20') and len(s) == 6:
            return s[2:]
        return s

    available_cr_weeks = [w[0] for w in db.session.query(CropStateRecord.week).distinct().all() if w[0]]
    matched_cr_week = None
    cut_norm = _normalizar_sem(cutoff_week)
    sel_norm = _normalizar_sem(selected_week)

    for aw in available_cr_weeks:
        aw_norm = _normalizar_sem(aw)
        if aw_norm == cut_norm or aw_norm == sel_norm or aw == selected_week or aw == cutoff_week or get_week_difference(selected_week, aw) == 0:
            matched_cr_week = aw
            break
    if not matched_cr_week and available_cr_weeks:
        matched_cr_week = available_cr_weeks[0]

    block_records_query = db.session.query(
        CropStateRecord.block_full, 
        CropStateRecord.zone, 
        CropStateRecord.crop_master
    )
    if matched_cr_week:
        block_records_query = block_records_query.filter(CropStateRecord.week == matched_cr_week)
    block_records = block_records_query.distinct().all()
    block_zone_map = {b[0].strip(): {'zone': (b[1] or '').strip(), 'crop': (b[2] or '').strip()} for b in block_records if b[0]}

    # Count beds configured
    total_beds_count = len(bed_configuration) if bed_configuration else 0

    # Available weeks list for dropdown (soporta años ISO de 52 y 53 semanas como 2026)
    base_lunes = datetime.date.fromisocalendar(now.isocalendar()[0], now.isocalendar()[1], 1)
    week_options = []
    for i in range(-1, 9):
        y_num, w_num, _ = (base_lunes + datetime.timedelta(weeks=i)).isocalendar()
        label = f"Semana {w_num:02d} ({y_num})"
        val = f"{y_num}-{w_num:02d}"
        is_target = (i == 2)
        week_options.append({'value': val, 'label': label, 'is_target': is_target})

    # Consolidated Dynamic Pivot Data (15-Day Purchase vs Foliar + Drench + Trichos + Presiembra)
    pivot_data = RequisitionService.get_consolidated_pivot_data(selected_week, requisition=requisition)
    if not requisition and pivot_data.get('requisition'):
        requisition = pivot_data['requisition']

    return render_template(
        'orden_compra/index_new.html',
        selected_week=selected_week,
        cutoff_week=cutoff_week,
        latest_available_week=latest_available_week,
        rotation=rotation,
        requisition=requisition,
        pivot_data=pivot_data,
        active_crops=active_crops,
        active_products=active_products,
        block_zone_map=block_zone_map,
        week_options=week_options,
        total_beds_count=total_beds_count,
        total_standard_beds_sum=total_standard_beds_sum,
        base_standard_beds_sum=base_standard_beds_sum,
        budget_standard_beds_sum=budget_standard_beds_sum,
        base_liters_sum=base_liters_sum,
        budget_liters_sum=budget_liters_sum,
        total_liters_sum=total_liters_sum,
        variety_summary_list=variety_summary_list,
        variety_real_summary_list=variety_real_summary_list,
        real_std_beds_sum=real_std_beds_sum,
        real_liters_sum=real_liters_sum,
        real_segments_count=real_segments_count,
        saved_budget_adjustments=budget_adjs,
        bed_configuration=bed_configuration,
        additional_products=additional_products,
        add_prod_beds_sum=add_prod_beds_sum,
        add_prod_liters_sum=add_prod_liters_sum,
        add_prod_items_count=add_prod_items_count
    )


@orden_compra_bp.route('/exportar-excel')
@login_required
@permission_required('orden_compra')
def exportar_excel():
    week = request.args.get('week')
    if not week:
        flash("Debe especificar una semana.", "danger")
        return redirect(url_for('orden_compra.index'))

    rot = Rotation.query.filter(
        Rotation.week == week,
        ~Rotation.status.in_(['ELIMINADA', 'NO_EJECUTADA', 'CANCELADA'])
    ).order_by(
        db.case((Rotation.status == 'APROBADA', 1), else_=2),
        Rotation.version.desc()
    ).first()

    if rot:
        req = RequisitionService.generate_or_update_forecast(rot.id)
    else:
        req = Requisition.query.filter_by(week=week).order_by(
            db.case((Requisition.status == 'APROBADO', 1), (Requisition.status == 'APROBADA', 1), else_=2),
            Requisition.id.asc()
        ).first()
        if not req:
            ext_check = RequisitionService._collect_external_program_demands(week)
            if ext_check.get('planned_totals'):
                req = RequisitionService.generate_or_update_forecast(rotation_id=None, week=week)
        if not req:
            flash(f"No se encontraron programas químicos (Fumigación ni Trichos) para la semana {week}.", "warning")
            return redirect(url_for('orden_compra.index', week=week))

    excel_stream = RequisitionService.export_requisition_to_excel(req)
    filename = f"Orden_Compra_Agroquimicos_15Dias_{req.week}.xlsx"
    return send_file(
        excel_stream,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename
    )


@orden_compra_bp.route('/recalculate-with-budget', methods=['POST'])
@login_required
@permission_required('orden_compra')
def recalculate_with_budget():
    """Recalcula la requisición sumando camas de presupuesto"""
    try:
        data = request.get_json()
        week = data.get('week')
        rotation_id = data.get('rotation_id')
        adjustments = data.get('adjustments', [])
        
        if not rotation_id:
            return jsonify({'success': False, 'error': 'No se especificó la rotación'}), 400
        
        rotation = Rotation.query.get(rotation_id)
        if not rotation:
            return jsonify({'success': False, 'error': 'Rotación no encontrada'}), 404
        
        # Get or create requisition
        requisition = Requisition.query.filter_by(rotation_id=rotation.id).first()
        if not requisition:
            requisition = RequisitionService.generate_or_update_forecast(rotation.id)
        
        # Save budget adjustments
        requisition.budget_adjustments_json = json.dumps(adjustments)
        db.session.commit()
        
        # Regenerate requisition with budget adjustments
        RequisitionService.recalculate_with_budget(requisition.id, adjustments)
        
        return jsonify({'success': True, 'message': 'Requisición recalculada con presupuesto'})
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@orden_compra_bp.route('/approve-order', methods=['POST'])
@login_required
@permission_required('orden_compra')
def approve_order():
    """Aprueba y congela la orden de compra (Fumigación + Trichos/Sólidos + Adicionales)"""
    try:
        data = request.get_json() if request.is_json else request.form
        week = (data.get('week') or '').strip()
        rotation_id = data.get('rotation_id')

        rotation = Rotation.query.get(rotation_id) if rotation_id else None
        requisition = None
        if rotation:
            requisition = Requisition.query.filter_by(rotation_id=rotation.id).first()
            week = week or rotation.week
        if not requisition and week:
            requisition = Requisition.query.filter_by(week=week).order_by(Requisition.id.asc()).first()
        if not requisition and (rotation or week):
            requisition = RequisitionService.generate_or_update_forecast(
                rotation_id=rotation.id if rotation else None,
                week=week
            )

        if not requisition:
            return jsonify({'success': False, 'error': 'No existe requisición para aprobar'}), 404

        # Approve requisition (frozen state)
        user_name = session.get('username') or session.get('name') or 'Ing. Agrónomo'
        requisition.status = 'APROBADO'
        requisition.approved_by = user_name
        requisition.approved_at = get_local_now()

        db.session.commit()
        record_audit('ORDEN_COMPRA', 'APPROVE', 'Requisition', requisition.id, details={'week': requisition.week, 'user': user_name, 'total_liters': requisition.total_liters})

        return jsonify({'success': True, 'message': f'Orden de compra aprobada exitosamente para la Semana {requisition.week}.'})

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@orden_compra_bp.route('/eliminar-orden', methods=['POST'])
@login_required
@permission_required('orden_compra')
def eliminar_orden():
    """Solo el Administrador puede eliminar/reiniciar una Orden de Compra aprobada"""
    try:
        if session.get('role') != 'ADMIN':
            return jsonify({
                'success': False, 
                'error': 'Permiso denegado: Solo los usuarios con rol Administrador pueden eliminar o reiniciar una Orden de Compra.'
            }), 403

        data = request.get_json() if request.is_json else request.form
        rotation_id = data.get('rotation_id')
        week = (data.get('week') or '').strip()

        rotation = Rotation.query.get(rotation_id) if rotation_id else None
        requisition = Requisition.query.filter_by(rotation_id=rotation.id).first() if rotation else None
        if not requisition and week:
            requisition = Requisition.query.filter_by(week=week).order_by(Requisition.id.asc()).first()
        if not requisition:
            return jsonify({'success': False, 'error': 'No existe orden de compra para eliminar'}), 404

        req_id = requisition.id
        req_week = requisition.week
        RequisitionItem.query.filter_by(requisition_id=req_id).delete()
        db.session.delete(requisition)
        db.session.commit()

        record_audit('ORDEN_COMPRA', 'DELETE_REQUISITION', 'Requisition', req_id, details={'week': req_week, 'admin': session.get('username')})

        return jsonify({'success': True, 'message': f'Orden de compra de la Semana {req_week} eliminada correctamente. Ya puedes recalcular nuevamente.'})

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@orden_compra_bp.route('/add-additional-product', methods=['POST'])
@login_required
@permission_required('orden_compra')
def add_additional_product():
    """Registra una compra de producto adicional con camas, litraje de aplicación y producto."""
    try:
        from app.shared.utils import round_product_amount

        data = request.get_json() if request.is_json else request.form
        week = (data.get('week') or '').strip()
        product_id = data.get('product_id')
        product_code = (data.get('product_code') or '').strip()

        if not week:
            return jsonify({'success': False, 'error': 'Debe especificar la semana de compra.'}), 400

        prod = None
        if product_id:
            try:
                prod = Product.query.get(int(product_id))
            except Exception:
                prod = None
        if not prod and product_code:
            prod = Product.query.filter(db.or_(Product.code == product_code, Product.commercial_name == product_code)).first()

        if not prod and not product_code:
            return jsonify({'success': False, 'error': 'Debe seleccionar un producto válido.'}), 400

        final_pcode = prod.code if prod else product_code
        final_pname = prod.commercial_name if prod else final_pcode
        unit = (data.get('dose_unit') or (prod.unit if prod else 'CC') or 'CC').strip().upper()

        try:
            beds = float(data.get('beds', 0) or 0)
        except (ValueError, TypeError):
            beds = 0.0

        try:
            liters = float(data.get('liters', 0) or 0)
        except (ValueError, TypeError):
            liters = 0.0

        try:
            liters_per_bed = float(data.get('liters_per_bed', 0) or 0)
        except (ValueError, TypeError):
            liters_per_bed = 0.0

        if liters <= 0 and beds > 0:
            l_bed = liters_per_bed if liters_per_bed > 0 else 5.0
            liters = round(beds * l_bed, 1)
        elif beds <= 0 and liters > 0:
            l_bed = liters_per_bed if liters_per_bed > 0 else 5.0
            beds = round(liters / l_bed, 1)

        try:
            dose = float(data.get('dose', 0) or 0)
        except (ValueError, TypeError):
            dose = float(prod.dose_fumigation or prod.dose_drench or 0.0) if prod else 0.0

        try:
            total_product = float(data.get('total_product', 0) or 0)
        except (ValueError, TypeError):
            total_product = 0.0

        if total_product <= 0:
            total_product = round_product_amount(liters * dose, unit)
        else:
            total_product = round_product_amount(total_product, unit)

        crop_name = (data.get('crop_name') or 'General').strip()
        reason = (data.get('reason') or 'Compra de Producto Adicional').strip()
        notes = (data.get('notes') or '').strip()

        # 1. Guardar como AdditionalApplication para que impacte en la requisición y el pivot
        add_app = AdditionalApplication(
            week=week,
            application_type='COMPRA_ADICIONAL',
            scheduled_day='Lunes',
            zone='COMPRAS',
            block_name='ADICIONAL',
            suffix='',
            crop_name=crop_name,
            bed_start=1,
            bed_end=int(beds) if beds >= 1 else 1,
            standard_beds=beds,
            liters_per_bed=liters_per_bed if liters_per_bed > 0 else (round(liters / beds, 2) if beds > 0 else 0.0),
            total_liters=liters,
            spray_lance='Estándar',
            product_id=prod.id if prod else None,
            product_code=final_pcode,
            dose_applied=dose,
            dose_unit=unit,
            total_product=total_product,
            operator=session.get('username') or 'Compras',
            reason=reason,
            notes=notes
        )
        db.session.add(add_app)
        db.session.flush()

        # 2. Sincronizar o sumar a Requisition / RequisitionItem
        rot = Rotation.query.filter(
            Rotation.week == week,
            Rotation.status != 'ELIMINADA'
        ).order_by(
            db.case((Rotation.status == 'APROBADA', 1), else_=2),
            Rotation.version.desc()
        ).first()

        req = None
        if rot:
            req = Requisition.query.filter_by(rotation_id=rot.id).first()
            if not req:
                req = RequisitionService.generate_or_update_forecast(rot.id)
        if not req:
            req = Requisition.query.filter_by(week=week).first()
            if not req:
                req = Requisition(
                    week=week,
                    title=f"Requisición de Agroquímicos Semana {week}",
                    status="PENDIENTE",
                    total_liters=liters
                )
                db.session.add(req)
                db.session.flush()

        if req:
            req_item = RequisitionItem.query.filter_by(requisition_id=req.id, product_code=final_pcode).first()
            if req_item:
                req_item.quantity_forecast = round_product_amount(float(req_item.quantity_forecast or 0.0) + total_product, unit)
                req_item.quantity_final = round_product_amount(float(req_item.quantity_final or 0.0) + total_product, unit)
            else:
                req_item = RequisitionItem(
                    requisition_id=req.id,
                    product_id=prod.id if prod else None,
                    product_code=final_pcode,
                    commercial_name=final_pname,
                    average_dose=dose,
                    unit=unit,
                    quantity_forecast=total_product,
                    quantity_final=total_product,
                    difference=0.0,
                    pest=prod.pest if prod else '',
                    notes=f"Adicional: {reason}"
                )
                db.session.add(req_item)
            req.total_liters = round(float(req.total_liters or 0.0) + liters, 1)

        db.session.commit()
        record_audit('ORDEN_COMPRA', 'ADD_ADDITIONAL_PRODUCT', 'AdditionalApplication', add_app.id,
                     details={'week': week, 'product': final_pcode, 'total_product': total_product, 'beds': beds, 'liters': liters})

        return jsonify({
            'success': True,
            'message': f'Producto adicional {final_pname} ({total_product} {unit}) registrado correctamente.',
            'item': {
                'id': add_app.id,
                'product_code': final_pcode,
                'commercial_name': final_pname,
                'beds': beds,
                'liters': liters,
                'dose': dose,
                'unit': unit,
                'total_product': total_product,
                'crop_name': crop_name,
                'reason': reason
            }
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@orden_compra_bp.route('/delete-additional-product/<int:app_id>', methods=['POST'])
@login_required
@permission_required('orden_compra')
def delete_additional_product(app_id):
    """Elimina una compra de producto adicional y ajusta la requisición."""
    try:
        from app.shared.utils import round_product_amount

        add_app = AdditionalApplication.query.get_or_404(app_id)
        week = add_app.week
        pcode = add_app.product_code
        total_prod = float(add_app.total_product or 0.0)
        tot_liters = float(add_app.total_liters or 0.0)
        unit = add_app.dose_unit or 'CC'

        req = Requisition.query.filter_by(week=week).first()
        if req:
            req_item = RequisitionItem.query.filter_by(requisition_id=req.id, product_code=pcode).first()
            if req_item:
                curr_qty = float(req_item.quantity_forecast or 0.0)
                if curr_qty <= total_prod:
                    if req_item.notes and 'Adicional' in req_item.notes:
                        db.session.delete(req_item)
                    else:
                        req_item.quantity_forecast = max(0.0, round_product_amount(curr_qty - total_prod, unit))
                        req_item.quantity_final = req_item.quantity_forecast
                else:
                    req_item.quantity_forecast = round_product_amount(curr_qty - total_prod, unit)
                    req_item.quantity_final = req_item.quantity_forecast
            req.total_liters = max(0.0, round(float(req.total_liters or 0.0) - tot_liters, 1))

        db.session.delete(add_app)
        db.session.commit()

        # Reconstruir requisición si aún no está aprobada para no dejar residuos en RequisitionItem
        if req and req.status not in ('APROBADO', 'APROBADA'):
            RequisitionService.generate_or_update_forecast(rotation_id=req.rotation_id, week=week)
        record_audit('ORDEN_COMPRA', 'DELETE_ADDITIONAL_PRODUCT', 'AdditionalApplication', app_id,
                     details={'week': week, 'product': pcode, 'amount': total_prod})

        return jsonify({'success': True, 'message': f'Producto adicional {pcode} eliminado de la orden de compra.'})
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
