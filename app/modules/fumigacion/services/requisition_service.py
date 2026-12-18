import io
import json
import datetime
import pandas as pd
from app.extensions import db
from app.shared.models import (
    Rotation, Requisition, RequisitionItem, 
    FumigationOrder, FumigationOrderProductSummary, 
    AdditionalApplication, Product
)
from app.modules.fumigacion.services.calculation_engine import CalculationEngine
from app.shared.utils import is_integer_unit, round_product_amount

# Mapeo explícito de insumos de fertilización / trichos / sólidos (misma tabla oficial que módulo Fertilización)
_FERT_EXPLICIT_MAP = {
    'RAIZAL': 'RAIZAL',
    'RAIZAL 400': 'RAIZAL',
    'HUMI': 'HUMI',
    'HUMISTAR': 'HUMI',
    'KTIONIC': 'K-TIONIC',
    'K-TIONIC': 'K-TIONIC',
    'TURBO ROOT': 'TURBO ROOT',
    'PILATUS': 'PILATUS',
    'TRICHOEB': 'TRICHOEB',
    'GLIOCEB': 'GLIOCEB',
    'ARTHROEB': 'ARTHROEB',
    'NEMATEB': 'NEMATEB',
    'NEMATEB FULMINANTE': 'NEMATEB',
    'FULMINANTE': 'FULMINANTE',
    'ALCAPLANT': 'ALCAPLANT',
    'MOSHE': 'FERT-MOSHE',
    'SULFATO DE POTASIO': 'SULFATO DE POTASIO',
    'SULFATO DE POTASIO SUELOS': 'SULFATO DE POTASIO SUELOS',
    'SULFATO DE MAGNESIO AGRICOLA': 'SULFATO MAGNESIO AGRICOLA',
    'SULFATO MAGNESIO AGRICOLA': 'SULFATO MAGNESIO AGRICOLA',
    'SULFATO MAGNESIO TECNICO F': 'SULFATO MAGNESIO TECNICO F',
    'SULFATO MAGNESIO TECNICO': 'SULFATO MAGNESIO TECNICO F',
    'SULFATO DE CALCIO': 'SULFATO CALCIO',
    'SULFATO CALCIO': 'SULFATO CALCIO',
    'NITRATO DE CALCIO IMP': 'NITRATO DE CALCIO IMP',
    'NITRATO DE CALCIO F': 'NITRATO DE CALCIO F',
    'TRADECORP HIERRO': 'TRADECORP HIERRO',
    'MURIATO DE POTASIO': 'MURIATO POTASIO',
    'MURIATO POTASIO': 'MURIATO POTASIO',
    'ABONO TRIPLE 15': 'ABONO TRIPLE 15',
}


def _norm_code(code: str) -> str:
    return (code or '').strip().upper()


def _resolve_chemical_product(p_name: str, prod_map: dict):
    raw = (p_name or '').strip().upper()
    if not raw:
        return None
    if raw in _FERT_EXPLICIT_MAP and _FERT_EXPLICIT_MAP[raw] in prod_map:
        return prod_map[_FERT_EXPLICIT_MAP[raw]]
    if raw in prod_map:
        return prod_map[raw]

    best_p = None
    best_l = 0
    for k, p_obj in prod_map.items():
        if raw.startswith('RAIZAL') and 'RAIZA' in k and 'RAIZAL' not in k:
            continue
        if k == raw:
            return p_obj
        if (raw.startswith(k) or k.startswith(raw)) and len(k) > best_l:
            best_p = p_obj
            best_l = len(k)
    if not best_p:
        for k, p_obj in prod_map.items():
            if raw.startswith('RAIZAL') and 'RAIZA' in k and 'RAIZAL' not in k:
                continue
            if (raw in k or k in raw) and len(k) > best_l:
                best_p = p_obj
                best_l = len(k)
    return best_p


class RequisitionService:

    @classmethod
    def _collect_fertilizacion_demand(cls, week: str, preloaded_products=None, order_approved: bool = True) -> dict:
        """
        Recolecta la demanda química de TODOS los programas de Fertilización / Drench / Trichos / Sólidos / Presiembras
        para la semana dada, usando exactamente las mismas reglas de dosis, volumen y resolución de productos
        que `procesar_calibracion_fertilizacion`.

        Retorna:
          - planned_totals: {code: {product_id, product_code, commercial_name, dose, dose_unit, quantity, pest, category}}
            (TODOS los ítems programados en la semana -> entran a Orden de Compra / Comprado 15 días)
          - executed_by_cat: {'TRICHOS': {code: qty}, 'DRENCH': {code: qty}}
            (Ítems asignados/editados/ejecutados/completados o históricos sin estado -> entran a Ejecutando)
          - details_by_code: {code: [detail_entry, ...]}
            (Consolidado limpio por Programa + Bomba + Cultivo para el despliegue [+])
          - total_liters: float
        """
        from app.modules.fertilizacion.models import DrenchItem
        from app.modules.fertilizacion.services.drench_service import _semana_filter

        planned_totals = {}
        executed_by_cat = {'TRICHOS': {}, 'DRENCH': {}, 'PRESIEMBRA': {}}
        details_by_code = {}
        total_liters = 0.0

        w_target = (week or '').strip()
        if not w_target:
            return {
                'planned_totals': planned_totals,
                'executed_by_cat': executed_by_cat,
                'details_by_code': details_by_code,
                'total_liters': 0.0
            }

        drench_items = DrenchItem.query.filter(_semana_filter(w_target)).all()
        if not drench_items:
            return {
                'planned_totals': planned_totals,
                'executed_by_cat': executed_by_cat,
                'details_by_code': details_by_code,
                'total_liters': 0.0
            }

        # Usar siempre el mismo orden determinístico (activos primero, inactivos solo como respaldo)
        all_prods = preloaded_products if preloaded_products is not None else Product.query.all()
        prod_map = {}
        for p in sorted(all_prods, key=lambda x: (0 if getattr(x, 'is_active', True) else 1, x.id or 0)):
            if p.commercial_name:
                k_cn = p.commercial_name.strip().upper()
                if k_cn not in prod_map:
                    prod_map[k_cn] = p
            if p.code:
                k_cd = p.code.strip().upper()
                if k_cd not in prod_map:
                    prod_map[k_cd] = p

        # Agrupar detalles por (p_code, category, mod_label, bomba_clean, crop_name, is_executed)
        grouped_details = {}

        for d_item in drench_items:
            c_camas = float(d_item.cantidad_camas or 0.0)
            if c_camas <= 0:
                continue

            b_name = (d_item.bomba or '').strip()
            if not b_name:
                continue
            b_upper = b_name.upper()
            clasif_upper = (d_item.clasificacion or '').upper()

            es_presiembra = ('PRESIEMBRA' in b_upper or 'PRESIEMBRA' in clasif_upper or 'PRESIEMBRAS' in clasif_upper)
            es_moshe = ('MOSHE' in clasif_upper or 'MOSHE' in b_upper)
            es_alcaplant = ('ALCAPLANT' in clasif_upper or 'ALCAPLANT' in b_upper)
            es_sol = es_moshe or es_alcaplant or any(
                k in b_upper or k in clasif_upper
                for k in ['SULFATO', 'POTASIO', 'MAGNESIO', 'CALCIO', 'SOLID', 'SÓLID']
            )

            if es_presiembra:
                v_cama = 0.0
                category = 'PRESIEMBRA'
                mod_label = 'Presiembras (Fondo Seco)'
                t_key = 'PRESIEMBRAS'
            elif es_moshe:
                v_cama = 30.0
                category = 'DRENCH'
                mod_label = 'Drench Sólidos (Moshe)'
                t_key = 'MOSHE'
            elif es_alcaplant:
                v_cama = 30.0
                category = 'DRENCH'
                mod_label = 'Drench Sólidos (Alcaplant)'
                t_key = 'ALCAPLANT'
            elif es_sol:
                v_cama = 30.0
                category = 'DRENCH'
                mod_label = 'Drench Sólidos'
                t_key = 'SOLIDOS'
            else:
                v_cama = 41.7
                category = 'TRICHOS'
                mod_label = 'Trichos & Biológicos'
                t_key = 'TRICHOS'

            lits_it = 0.0 if es_presiembra else round(c_camas * v_cama, 1)
            total_liters += lits_it

            est_cal = (getattr(d_item, 'estado_calibracion', None) or '').strip().upper()
            # Regla de ejecución en Compras y Abastecimiento (homologada con Fumigación):
            # - Si la Orden de Compra aún NO está aprobada, solo cuenta como "Ejecutando" lo literalmente
            #   marcado como EJECUTADA / completado (lo proyectado/pre-asignado queda solo en Comprado + Planificación).
            # - Una vez aprobada la Orden de Compra, todo programa oficialmente emitido (ASIGNADO / EJECUTADA / completado
            #   o histórico sin estado) descuenta en Drench / Trichos / Presiembra; BORRADOR / EDITADO / SIN_TOCAR siguen en Planificación.
            if order_approved:
                is_executed = bool(
                    getattr(d_item, 'completado', False)
                    or est_cal in ('ASIGNADO', 'EJECUTADA', '')
                )
            else:
                is_executed = bool(
                    getattr(d_item, 'completado', False)
                    or est_cal == 'EJECUTADA'
                )

            crop_name = (d_item.cultivo or 'General').strip()
            blq_str = (d_item.bloque or '').strip()

            parts = [p.strip().upper() for p in b_name.split(',') if p.strip()]
            for p_name in parts:
                p_match = _resolve_chemical_product(p_name, prod_map)
                p_code = _norm_code(p_match.code if p_match else p_name)
                comm_name = (p_match.commercial_name if p_match else p_name) or p_code
                unit = (p_match.unit if p_match else 'GR') or 'GR'

                base_dose = None
                if p_match:
                    if es_presiembra or t_key == 'PRESIEMBRAS':
                        base_dose = p_match.dose_presiembra or p_match.dose_solidos or p_match.dose_drench
                    elif t_key == 'MOSHE':
                        base_dose = p_match.dose_moshe or p_match.dose_solidos or p_match.dose_drench
                    elif t_key == 'ALCAPLANT':
                        base_dose = p_match.dose_alcaplant or p_match.dose_solidos or p_match.dose_drench
                    elif es_sol:
                        base_dose = p_match.dose_solidos or p_match.dose_drench
                    else:
                        base_dose = p_match.dose_trichos or p_match.dose_drench

                if base_dose is None:
                    if es_presiembra:
                        base_dose = 100.0
                    elif t_key == 'MOSHE':
                        base_dose = 1.0
                    elif t_key == 'ALCAPLANT':
                        base_dose = 2.5
                    else:
                        base_dose = 0.05

                diff_dose = getattr(d_item, 'dosis_diferenciada', None) or (p_match.dose_diferenciada if p_match else None)
                eff_dose = float(diff_dose if diff_dose is not None else base_dose)

                if es_presiembra:
                    tot_qty = round(eff_dose * c_camas, 2)
                else:
                    tot_qty = round(eff_dose * lits_it, 2)

                if tot_qty <= 0:
                    continue

                # 1. Sumar a la demanda proyectada (para Orden de Compra / Comprado 15 Días)
                if p_code not in planned_totals:
                    planned_totals[p_code] = {
                        'product_id': p_match.id if p_match else None,
                        'product_code': p_code,
                        'commercial_name': comm_name,
                        'dose': eff_dose,
                        'dose_unit': unit,
                        'quantity': 0.0,
                        'pest': (p_match.pest if p_match and p_match.pest else mod_label),
                        'category': category
                    }
                planned_totals[p_code]['quantity'] += tot_qty

                # 2. Si está asignado/ejecutado, sumar a la columna real correspondiente (TRICHOS o DRENCH)
                if is_executed:
                    executed_by_cat[category][p_code] = executed_by_cat[category].get(p_code, 0.0) + tot_qty

                # 3. Agrupar detalle consolidado para el botón [+]
                det_mod = mod_label if is_executed else f"Planificación {mod_label} (Sin asignar)"
                g_key = (p_code, det_mod, b_name, crop_name, unit)
                if g_key not in grouped_details:
                    grouped_details[g_key] = {
                        'module': det_mod,
                        'bomba': b_name,
                        'crop_name': crop_name,
                        'unit': unit,
                        'beds': 0.0,
                        'liters': 0.0,
                        'amount': 0.0,
                        'blocks': set(),
                        'ages': set(),
                        'is_executed': is_executed
                    }
                gd = grouped_details[g_key]
                gd['beds'] += c_camas
                gd['liters'] += lits_it
                gd['amount'] += tot_qty
                if blq_str:
                    gd['blocks'].add(blq_str)
                if d_item.edad is not None:
                    gd['ages'].add(int(d_item.edad))

        for (p_code, det_mod, b_name, crop_name, unit), gd in grouped_details.items():
            if p_code not in details_by_code:
                details_by_code[p_code] = []
            n_blqs = len(gd['blocks'])
            ages_sorted = sorted(gd['ages'])
            age_txt = f"Edad {ages_sorted[0]}-{ages_sorted[-1]}" if len(ages_sorted) > 1 else (f"Edad {ages_sorted[0]}" if ages_sorted else "")
            blq_txt = f"{n_blqs} blq" if n_blqs != 1 else f"Blq {next(iter(gd['blocks']))}"
            prog_parts = [p for p in [b_name, age_txt, blq_txt] if p]
            details_by_code[p_code].append({
                'module': det_mod,
                'program': " • ".join(prog_parts),
                'crop_name': crop_name,
                'beds': round(gd['beds'], 1),
                'liters': round(gd['liters'], 1) if gd['liters'] > 0 else None,
                'amount': round_product_amount(gd['amount'], unit),
                'unit': unit
            })

        return {
            'planned_totals': planned_totals,
            'executed_by_cat': executed_by_cat,
            'details_by_code': details_by_code,
            'total_liters': round(total_liters, 1)
        }

    @classmethod
    def _collect_external_program_demands(cls, week: str, preloaded_products=None, order_approved: bool = True) -> dict:
        """
        Punto central extensible para consolidar químicos de TODOS los módulos fuera de Fumigación Foliar.
        Actualmente incluye:
          - Fertilización (Trichos & Biológicos, Moshe, Alcaplant, Sólidos, Presiembras)
        Cuando se implementen nuevos módulos (ej. Desinfecciones), basta con agregar su colector aquí
        para que impacte automáticamente en Orden de Compra, Tabla Consolidada y Excel.
        """
        return cls._collect_fertilizacion_demand(
            week,
            preloaded_products=preloaded_products,
            order_approved=order_approved
        )

    @classmethod
    def _rebuild_requisition_items(cls, req: Requisition, rotation=None, budget_adjustments=None, cached_crop_records=None, preloaded_products=None) -> Requisition:
        """
        Reconstruye los RequisitionItem de una requisición NO aprobada consolidando:
        1. Rotación de Fumigación Foliar (si existe)
        2. Holguras / Camas de Presupuesto (budget_adjustments)
        3. Todos los programas químicos externos (Trichos, Sólidos/Moshe/Alcaplant, Presiembras, y futuros módulos)
        4. Compras Adicionales manuales (AdditionalApplication tipo COMPRA_ADICIONAL)
        """
        product_totals = {}
        total_liters_all = 0.0

        def _add_product(p_id, p_code, comm_name, dose, unit, qty, pest):
            key = _norm_code(p_code)
            if not key or qty <= 0:
                return
            if key not in product_totals:
                product_totals[key] = {
                    'product_id': p_id,
                    'product_code': key,
                    'commercial_name': comm_name or key,
                    'dose': float(dose or 0.0),
                    'dose_unit': (unit or 'CC').strip().upper(),
                    'quantity_forecast': 0.0,
                    'pest': pest or ''
                }
            product_totals[key]['quantity_forecast'] += float(qty)

        # 1. Fumigación Foliar (Rotación activa, respetando Mesa de Calibración si fue editada)
        if rotation:
            rev_by_round = {}
            if rotation.review_data_by_round_json:
                try:
                    rev_by_round = json.loads(rotation.review_data_by_round_json) or {}
                except Exception:
                    rev_by_round = {}
            draft_review_segs = None
            if not rev_by_round and rotation.review_data_json:
                try:
                    draft_review_segs = json.loads(rotation.review_data_json)
                except Exception:
                    draft_review_segs = None

            for r in rotation.rounds:
                custom_segs = rev_by_round.get(str(r.id)) if rev_by_round else draft_review_segs
                calc = CalculationEngine.calculate_round(
                    r,
                    custom_review_segments=custom_segs,
                    cached_crop_records=cached_crop_records
                )
                total_liters_all += calc['totals']['total_liters']
                for ps in calc['product_summaries']:
                    _add_product(
                        ps.get('product_id'),
                        ps.get('product_code'),
                        ps.get('commercial_name'),
                        ps.get('dose'),
                        ps.get('dose_unit'),
                        ps.get('total_required_quantity', 0.0),
                        ps.get('pest')
                    )

        # 2. Holguras / Presupuesto
        if budget_adjustments is None and req.budget_adjustments_json:
            try:
                budget_adjustments = json.loads(req.budget_adjustments_json)
            except Exception:
                budget_adjustments = []

        if rotation and budget_adjustments:
            for adj in budget_adjustments:
                crop_name = (adj.get('crop_name') or '').strip()
                age = adj.get('age')
                stage = (adj.get('stage') or 'VEGETATIVO').strip().upper()
                try:
                    beds = float(adj.get('beds', 0) or 0)
                except (ValueError, TypeError):
                    beds = 0.0
                if not crop_name or beds <= 0:
                    continue

                liters_per_bed = None
                if adj.get('liters_per_bed'):
                    try:
                        liters_per_bed = float(adj.get('liters_per_bed'))
                    except (ValueError, TypeError):
                        liters_per_bed = None

                if not liters_per_bed or liters_per_bed <= 0:
                    lit_calc, found = CalculationEngine.get_liters_per_bed(crop_name, age)
                    if found and lit_calc > 0:
                        liters_per_bed = lit_calc
                    else:
                        if 'VEG' in stage or (age is not None and float(age) < 10):
                            liters_per_bed = 3.0
                        elif 'PROD' in stage:
                            liters_per_bed = 7.0
                        else:
                            liters_per_bed = 5.0
                adj['liters_per_bed'] = liters_per_bed

                matching_rounds_found = False
                for r in rotation.rounds:
                    round_items = [it for it in r.items if (it.crop_name or '').strip().upper() == crop_name.upper()]
                    stage_matched = [it for it in round_items if (it.phenological_stage or '').strip().upper() == stage]
                    target_items = stage_matched if stage_matched else round_items
                    if target_items:
                        matching_rounds_found = True
                        round_liters = beds * liters_per_bed
                        total_liters_all += round_liters
                        for item in target_items:
                            if not item.product:
                                continue
                            dose = float(item.dose_applied or 0.0)
                            _add_product(
                                item.product_id,
                                item.product.code,
                                item.product.commercial_name,
                                dose,
                                item.dose_unit or item.product.unit,
                                dose * round_liters,
                                item.product.pest
                            )
                if not matching_rounds_found:
                    total_liters_all += beds * liters_per_bed

        # 3. Programas externos (Trichos, Sólidos/Moshe/Alcaplant, Presiembras y futuros módulos)
        ext_demand = cls._collect_external_program_demands(req.week, preloaded_products=preloaded_products)
        total_liters_all += ext_demand.get('total_liters', 0.0)
        for p_info in ext_demand.get('planned_totals', {}).values():
            _add_product(
                p_info['product_id'],
                p_info['product_code'],
                p_info['commercial_name'],
                p_info['dose'],
                p_info['dose_unit'],
                p_info['quantity'],
                p_info['pest']
            )

        # 4. Compras Adicionales manuales (COMPRA_ADICIONAL)
        manual_adds = AdditionalApplication.query.filter_by(
            week=req.week,
            application_type='COMPRA_ADICIONAL'
        ).all()
        if manual_adds:
            all_prods = preloaded_products if preloaded_products is not None else Product.query.all()
            pmap_code = {_norm_code(p.code): p for p in all_prods if p.code}
            for ma in manual_adds:
                c_key = _norm_code(ma.product_code)
                prod = pmap_code.get(c_key)
                total_liters_all += float(ma.total_liters or 0.0)
                _add_product(
                    ma.product_id or (prod.id if prod else None),
                    c_key,
                    prod.commercial_name if prod else c_key,
                    ma.dose_applied,
                    ma.dose_unit or (prod.unit if prod else 'CC'),
                    float(ma.total_product or 0.0),
                    ma.reason or 'Compra Adicional'
                )

        req.total_liters = round(total_liters_all, 1)
        RequisitionItem.query.filter_by(requisition_id=req.id).delete()
        db.session.flush()

        for p_info in product_totals.values():
            qty_f = round_product_amount(p_info['quantity_forecast'], p_info['dose_unit'])
            item = RequisitionItem(
                requisition_id=req.id,
                product_id=p_info['product_id'],
                product_code=p_info['product_code'],
                commercial_name=p_info['commercial_name'],
                average_dose=p_info['dose'],
                unit=p_info['dose_unit'],
                quantity_forecast=qty_f,
                quantity_final=qty_f,
                difference=0.0,
                pest=p_info['pest']
            )
            db.session.add(item)

        db.session.commit()
        return req

    @classmethod
    def generate_or_update_forecast(cls, rotation_id: int = None, title: str = None, cached_crop_records=None, week: str = None) -> Requisition:
        """
        Generates or updates the 15-day advance purchase requisition consolidating:
        - Fumigación Foliar (Rotation plan)
        - Fertilización / Trichos / Sólidos / Presiembras
        - Compras Adicionales y Holguras
        Si la requisición ya está APROBADA, se conserva inmutable.
        """
        rotation = Rotation.query.get_or_404(rotation_id) if rotation_id else None
        target_week = (rotation.week if rotation else (week or '')).strip()

        req = None
        if rotation:
            req = Requisition.query.filter_by(rotation_id=rotation.id).first()
        if not req and target_week:
            req = Requisition.query.filter_by(week=target_week).order_by(
                db.case((Requisition.status == 'APROBADO', 1), (Requisition.status == 'APROBADA', 1), else_=2),
                Requisition.id.desc()
            ).first()
            if req and rotation:
                if req.status not in ('APROBADO', 'APROBADA'):
                    # Re-vincular requisición borrador a la rotación activa vigente
                    req.rotation_id = rotation.id
                elif req.rotation_id is None:
                    req.rotation_id = rotation.id

        if req and req.status in ('APROBADO', 'APROBADA'):
            # Preserve approved/frozen requisition so purchase forecast is never overwritten!
            return req

        if not req:
            req = Requisition(
                rotation_id=rotation.id if rotation else None,
                week=target_week,
                title=title or f"Requisición de Agroquímicos Semana {target_week}",
                status="PEDIDO_INICIAL",
                total_liters=0.0
            )
            db.session.add(req)
            db.session.flush()
        elif target_week and req.week != target_week:
            req.week = target_week

        return cls._rebuild_requisition_items(
            req,
            rotation=rotation,
            cached_crop_records=cached_crop_records
        )

    @classmethod
    def get_comparison_data(cls, rotation_id: int, cached_crop_records=None, preloaded_rotation=None, preloaded_requisition=None, preloaded_add_apps=None, preloaded_products=None):
        """
        Builds the unified comparative data between:
        1. Cantidad Comprada (Requisición 15 días)
        2. Cantidad Ejecutada Real (Órdenes de Rotación generadas con el nuevo plano)
        3. Aplicaciones Adicionales / Extras de la semana
        4. Total Requerido Real = Ejecutado + Extras
        5. Diferencia = Total Requerido Real - Comprado
        """
        rotation = preloaded_rotation or Rotation.query.options(
            db.defer(Rotation.review_data_json),
            db.defer(Rotation.review_data_by_round_json)
        ).get_or_404(rotation_id)
        req = preloaded_requisition or Requisition.query.options(
            db.selectinload(Requisition.items)
        ).filter_by(rotation_id=rotation.id).first()
        if not req:
            req = cls.generate_or_update_forecast(rotation_id, cached_crop_records=cached_crop_records)

        # Forecast items from purchase order
        forecast_by_code = {it.product_code: it for it in req.items}

        # Real quantities from generated orders across all active rotations for this week (sin cargar megabytes de JSON)
        rot_ids = [
            r[0] for r in db.session.query(Rotation.id).filter(
                Rotation.week == rotation.week,
                Rotation.status != 'ELIMINADA'
            ).all()
        ]
        orders = FumigationOrder.query.options(
            db.selectinload(FumigationOrder.products_summary)
        ).filter(FumigationOrder.rotation_id.in_(rot_ids)).all() if rot_ids else []
        orders_by_code = {}
        for ord in orders:
            for ps in ord.products_summary:
                c = ps.product_code
                if c not in orders_by_code:
                    orders_by_code[c] = {
                        'product_code': c,
                        'commercial_name': ps.commercial_name,
                        'unit': ps.dose_unit,
                        'quantity_orders': 0.0,
                        'dose': ps.dose,
                        'pest': ps.pest
                    }
                orders_by_code[c]['quantity_orders'] += ps.total_required_quantity

        # Additional / Spot applications for this week
        add_apps = preloaded_add_apps if preloaded_add_apps is not None else AdditionalApplication.query.filter_by(week=rotation.week).all()
        extras_by_code = {}
        for a in add_apps:
            c = a.product_code
            if c not in extras_by_code:
                extras_by_code[c] = {
                    'product_code': c,
                    'unit': a.dose_unit,
                    'quantity_extras': 0.0,
                    'reasons': []
                }
            extras_by_code[c]['quantity_extras'] += a.total_product
            if a.reason and a.reason not in extras_by_code[c]['reasons']:
                extras_by_code[c]['reasons'].append(a.reason)

        # Combine all product codes
        all_codes = list(set(list(forecast_by_code.keys()) + list(orders_by_code.keys()) + list(extras_by_code.keys())))
        all_codes.sort()

        # Batch load all products to avoid N+1 queries
        all_prods_list = preloaded_products if preloaded_products is not None else Product.query.all()
        products_map = {p.code: p for p in all_prods_list}

        comparison_rows = []
        for code in all_codes:
            f_item = forecast_by_code.get(code)
            o_item = orders_by_code.get(code)
            e_item = extras_by_code.get(code)

            # Determine product info
            prod = products_map.get(code)
            comm_name = prod.commercial_name if prod else (f_item.commercial_name if f_item else (o_item['commercial_name'] if o_item else code))
            unit = prod.unit if prod else (f_item.unit if f_item else (o_item['unit'] if o_item else (e_item['unit'] if e_item else 'CC')))
            pest = prod.pest if prod else (f_item.pest if f_item else (o_item['pest'] if o_item else 'Adicional'))

            qty_forecast = f_item.quantity_forecast if f_item else 0.0
            qty_orders = o_item['quantity_orders'] if o_item else 0.0
            qty_extras = e_item['quantity_extras'] if e_item else 0.0

            total_real = qty_orders + qty_extras

            # Determine product origin
            extra_reasons_list = e_item['reasons'] if e_item else []
            extra_reasons_str = ", ".join(extra_reasons_list) if extra_reasons_list else ""

            if qty_forecast > 0 and qty_extras > 0:
                origin = 'AMBOS'
                origin_label = 'Rotación + Extra'
                origin_badge = 'bg-dark text-white'
            elif qty_forecast > 0:
                origin = 'ROTACION'
                origin_label = 'Rotación (15 Días)'
                origin_badge = 'bg-primary text-white'
            elif qty_extras > 0:
                origin = 'EXTRA'
                origin_label = 'Extra / Mancha'
                origin_badge = 'bg-danger text-white'
            else:
                origin = 'OTRO'
                origin_label = 'Orden Directa'
                origin_badge = 'bg-secondary text-white'

            # Difference and Superavit / Deficit logic
            # If Comprado > Ejecutando -> Superávit (Sobra producto) -> Verde Fosforescente
            # If Ejecutando > Comprado -> Déficit (Falta comprar) -> Rojo
            if qty_forecast > total_real:
                diff_type = 'SUPERAVIT'
                diff_val = round_product_amount(qty_forecast - total_real, unit)
                diff_display = f"+{diff_val}"
                diff_badge_text = f"+{diff_val} (Sobra)"
                diff_cell_class = 'diff-cell-superavit'
                status_label = f'SUPERÁVIT (+{diff_val} {unit})'
            elif total_real > qty_forecast:
                diff_type = 'DEFICIT'
                diff_val = round_product_amount(total_real - qty_forecast, unit)
                diff_display = f"-{diff_val}"
                diff_badge_text = f"-{diff_val} (Falta)"
                diff_cell_class = 'diff-cell-deficit'
                status_label = f'DÉFICIT (-{diff_val} {unit})'
            else:
                diff_type = 'EXACTO'
                diff_val = 0.0
                diff_display = "0.0"
                diff_badge_text = "0.0 (Exacto)"
                diff_cell_class = 'diff-cell-neutral'
                status_label = 'EXACTO (0.0)'

            comparison_rows.append({
                'product_code': code,
                'commercial_name': comm_name,
                'unit': unit,
                'origin': origin,
                'origin_label': origin_label,
                'origin_badge': origin_badge,
                'extra_reasons_str': extra_reasons_str,
                'quantity_forecast': round_product_amount(qty_forecast, unit),
                'quantity_orders': round_product_amount(qty_orders, unit),
                'quantity_extras': round_product_amount(qty_extras, unit),
                'total_real': round_product_amount(total_real, unit),
                'difference': diff_val,
                'diff_type': diff_type,
                'diff_display': diff_display,
                'diff_badge_text': diff_badge_text,
                'diff_cell_class': diff_cell_class,
                'status': diff_type,
                'status_label': status_label,
                'pest': pest
            })

        # Calculate totals
        total_forecast = sum(r['quantity_forecast'] for r in comparison_rows)
        total_orders = sum(r['quantity_orders'] for r in comparison_rows)
        total_extras = sum(r['quantity_extras'] for r in comparison_rows)
        total_real_all = sum(r['total_real'] for r in comparison_rows)

        return {
            'requisition': req,
            'rotation': rotation,
            'rows': comparison_rows,
            'totals': {
                'total_forecast': round(total_forecast, 2),
                'total_orders': round(total_orders, 2),
                'total_extras': round(total_extras, 2),
                'total_real': round(total_real_all, 2)
            }
        }

    @classmethod
    def get_variety_breakdown_data(cls, rotation_id: int, cached_crop_records=None, precalculated_base_rounds=None, preloaded_rotation=None, preloaded_requisition=None, preloaded_add_apps=None, preloaded_products=None) -> list:
        """
        Builds a comprehensive breakdown of chemical allocation per crop / variety and phenological stage,
        enabling agronomists to quickly see how much chemical is assigned to each crop/variety (e.g. VERONICA, HYPERICUM).
        """
        rotation = preloaded_rotation or Rotation.query.get_or_404(rotation_id)
        breakdown_dict = {}
        
        # Batch load products to avoid N+1 queries
        all_prods = preloaded_products if preloaded_products is not None else Product.query.all()
        products_by_id = {p.id: p for p in all_prods}
        products_by_code = {p.code: p for p in all_prods}

        # 1. From rotation rounds (reutilizar cálculo base si ya se ejecutó)
        rounds_iter = (
            [(entry['round'], entry['calc']) for entry in precalculated_base_rounds]
            if precalculated_base_rounds is not None
            else [(r, CalculationEngine.calculate_round(r, cached_crop_records=cached_crop_records)) for r in rotation.rounds]
        )
        for r, calc in rounds_iter:
            for seg in calc.get('segments', []):
                c_name = (seg.get('crop_name') or 'SIN CULTIVO').strip().upper()
                stage = (seg.get('phenological_stage') or 'VEGETATIVO').strip().upper()
                std_beds = float(seg.get('standard_beds') or 0.0)
                tot_liters = float(seg.get('total_liters') or 0.0)
                
                for p in seg.get('products_detail', []):
                    p_code = p.get('product_code')
                    if not p_code:
                        continue
                    key = (c_name, stage, p_code)
                    if key not in breakdown_dict:
                        breakdown_dict[key] = {
                            'crop_name': c_name,
                            'stage': stage,
                            'product_code': p_code,
                            'commercial_name': p.get('commercial_name') or p_code,
                            'dose': p.get('dose', 0.0),
                            'unit': p.get('dose_unit') or 'CC',
                            'standard_beds': 0.0,
                            'total_liters': 0.0,
                            'total_product': 0.0,
                            'rounds_list': []
                        }
                    breakdown_dict[key]['standard_beds'] += std_beds
                    breakdown_dict[key]['total_liters'] += tot_liters
                    breakdown_dict[key]['total_product'] += float(p.get('product_amount') or 0.0)
                    r_label = f"{r.name} ({r.scheduled_day})"
                    if r_label not in breakdown_dict[key]['rounds_list']:
                        breakdown_dict[key]['rounds_list'].append(r_label)

        # 2. From extra applications
        add_apps = preloaded_add_apps if preloaded_add_apps is not None else AdditionalApplication.query.filter_by(week=rotation.week).all()
        for a in add_apps:
            c_name = (a.crop_name or 'EXTRA / GENERAL').strip().upper()
            stage = 'EXTRA'
            p_code = a.product_code
            if not p_code:
                continue
            key = (c_name, stage, p_code)
            if key not in breakdown_dict:
                prod = products_by_id.get(a.product_id) if a.product_id else products_by_code.get(p_code)
                comm_name = prod.commercial_name if prod else p_code
                unit = prod.unit if prod else (a.dose_unit or 'CC')
                breakdown_dict[key] = {
                    'crop_name': c_name,
                    'stage': stage,
                    'product_code': p_code,
                    'commercial_name': comm_name,
                    'dose': a.dose_applied,
                    'unit': unit,
                    'standard_beds': 0.0,
                    'total_liters': 0.0,
                    'total_product': 0.0,
                    'rounds_list': ['Aplicación Extra / Mancha']
                }
            breakdown_dict[key]['standard_beds'] += a.standard_beds
            breakdown_dict[key]['total_liters'] += a.total_liters
            breakdown_dict[key]['total_product'] += a.total_product
            if 'Aplicación Extra / Mancha' not in breakdown_dict[key]['rounds_list']:
                breakdown_dict[key]['rounds_list'].append('Aplicación Extra / Mancha')

        # 3. From budget adjustments in requisition (Holguras / Presupuesto)
        req = preloaded_requisition or Requisition.query.filter_by(rotation_id=rotation.id).first()
        if req and req.budget_adjustments_json:
            try:
                import json
                adjs = json.loads(req.budget_adjustments_json)
                from app.shared.models import Litraje
                for adj in adjs:
                    c_name = (adj.get('crop_name') or 'SIN CULTIVO').strip().upper()
                    stage = (adj.get('stage') or 'VEGETATIVO').strip().upper()
                    beds = float(adj.get('beds') or 0.0)
                    age = int(adj.get('age') or 2)
                    
                    liters_per_bed = None
                    if adj.get('liters_per_bed'):
                        try:
                            liters_per_bed = float(adj.get('liters_per_bed'))
                        except (ValueError, TypeError):
                            liters_per_bed = None
                    
                    if not liters_per_bed or liters_per_bed <= 0:
                        lit_calc, found = CalculationEngine.get_liters_per_bed(adj.get('crop_name'), age)
                        if found and lit_calc > 0:
                            liters_per_bed = lit_calc
                        else:
                            if 'VEG' in stage or (age is not None and float(age) < 10):
                                liters_per_bed = 3.0
                            elif 'PROD' in stage:
                                liters_per_bed = 7.0
                            else:
                                liters_per_bed = 5.0
                    
                    # Products applied for this crop & stage in rotation rounds
                    for r in rotation.rounds:
                        matching_prods = [
                            it for it in r.items
                            if it.crop_name.strip().upper() == c_name
                        ]
                        stage_prods = [
                            it for it in matching_prods
                            if it.phenological_stage.strip().upper() == stage
                        ]
                        target_prods = stage_prods if stage_prods else matching_prods
                        
                        if target_prods:
                            round_liters = beds * liters_per_bed
                            for item in target_prods:
                                p_code = item.product.code
                                key = (c_name, f"{stage} (HOLGURA)", p_code)
                                dose = item.dose_applied
                                add_amt = dose * round_liters
                                if key not in breakdown_dict:
                                    breakdown_dict[key] = {
                                        'crop_name': c_name,
                                        'stage': f"{stage} (HOLGURA)",
                                        'product_code': p_code,
                                        'commercial_name': item.product.commercial_name,
                                        'dose': dose,
                                        'unit': item.dose_unit,
                                        'standard_beds': 0.0,
                                        'total_liters': 0.0,
                                        'total_product': 0.0,
                                        'rounds_list': [f"Holgura {r.name}"]
                                    }
                                breakdown_dict[key]['standard_beds'] += beds
                                breakdown_dict[key]['total_liters'] += round_liters
                                breakdown_dict[key]['total_product'] += add_amt
            except Exception:
                pass

        results = []
        for key, item in breakdown_dict.items():
            u = item['unit']
            results.append({
                'crop_name': item['crop_name'],
                'stage': item['stage'],
                'product_code': item['product_code'],
                'commercial_name': item['commercial_name'],
                'dose': item['dose'],
                'unit': u,
                'standard_beds': round(item['standard_beds'], 2),
                'total_liters': round(item['total_liters'], 1),
                'total_product': round_product_amount(item['total_product'], u),
                'rounds_str': ", ".join(item['rounds_list'])
            })
            
        results.sort(key=lambda x: (x['crop_name'], x['stage'], x['product_code']))
        return results

    @classmethod
    def get_consolidated_pivot_data(cls, week: str, requisition=None) -> dict:
        """
        Builds a multi-module dynamic pivot table for a given week:
        Consolidates Demand across:
        - 15-Day Purchase Order (Requisition forecast: Fumigación + Drench/Sólidos + Trichos + Presiembra + Adicionales)
        - Fumigación Foliar (Weekly Rotation Orders + Spot Extra Applications)
        - Drench / Sólidos (Moshe, Alcaplant, Sólidos, Extras Drench)
        - Trichos (Biological inoculations & enraizantes)
        - Presiembra (Espolvoreo seco / fondo de siembra edad 0)
        
        Garantiza que TODO producto con cantidad > 0 tenga desglose [+] de su origen/programa.
        """
        week = (week or '').strip()
        all_rotations = Rotation.query.filter(
            Rotation.week == week,
            ~Rotation.status.in_(['ELIMINADA', 'NO_EJECUTADA', 'CANCELADA'])
        ).order_by(
            db.case((Rotation.status == 'APROBADA', 1), else_=2),
            Rotation.version.desc()
        ).all()
        rotation = all_rotations[0] if all_rotations else None

        req = requisition
        if not req and rotation:
            req = Requisition.query.filter_by(rotation_id=rotation.id).first()
        if not req:
            req = Requisition.query.filter(
                Requisition.week == week
            ).order_by(
                db.case((Requisition.status == 'APROBADO', 1), (Requisition.status == 'APROBADA', 1), else_=2),
                Requisition.id.desc()
            ).first()
            # Proteger contra requisición heredada de otra semana/rotación eliminada
            if req and rotation and req.rotation_id and req.rotation_id != rotation.id and req.status not in ('APROBADO', 'APROBADA'):
                req = None

        if not req and rotation:
            req = cls.generate_or_update_forecast(rotation.id)
        elif req and req.status not in ('APROBADO', 'APROBADA'):
            # Mientras la orden NO esté aprobada, mantenerla sincronizada con Fumigación + Trichos/Drench/Presiembra
            req = cls._rebuild_requisition_items(req, rotation=rotation)

        all_prods_list = Product.query.all()
        products_by_code = {_norm_code(p.code): p for p in all_prods_list if p.code}

        forecast_by_code = {}
        if req:
            req_items_fresh = RequisitionItem.query.filter_by(requisition_id=req.id).all()
            for it in req_items_fresh:
                c_key = _norm_code(it.product_code)
                if not c_key:
                    continue
                if c_key not in forecast_by_code:
                    forecast_by_code[c_key] = {
                        'item': it,
                        'quantity_forecast': float(it.quantity_forecast or 0.0)
                    }
                else:
                    forecast_by_code[c_key]['quantity_forecast'] += float(it.quantity_forecast or 0.0)

        # 1. Fumigación Orders (Aggregated across ALL active rotations of this week with exact crop breakdown)
        fumi_by_code = {}
        fumi_details_by_code = {}
        executed_rounds_by_code = {}
        if all_rotations:
            rot_ids = [rot.id for rot in all_rotations]
            orders = FumigationOrder.query.filter(
                FumigationOrder.rotation_id.in_(rot_ids)
            ).order_by(FumigationOrder.round_number.asc()).all()

            for ord in orders:
                program_label = f"Vuelta {ord.round_number} ({ord.scheduled_day}) • {ord.order_number}"

                if ord.details and len(ord.details) > 0:
                    order_crop_map = {}
                    for d in ord.details:
                        c = _norm_code(d.product_code)
                        if not c or c == 'SIN PRODUCTO':
                            continue
                        crop = (d.crop_name or 'General').strip()
                        key = (c, crop)
                        if key not in order_crop_map:
                            order_crop_map[key] = {
                                'product_code': c,
                                'crop_name': crop,
                                'unit': d.unit or 'CC',
                                'beds': 0.0,
                                'liters': 0.0,
                                'amount': 0.0
                            }
                        order_crop_map[key]['beds'] += float(d.standard_beds or 0.0)
                        order_crop_map[key]['liters'] += float(d.total_liters or 0.0)
                        order_crop_map[key]['amount'] += float(d.product_amount or 0.0)

                    for (c, crop), info in order_crop_map.items():
                        fumi_by_code[c] = fumi_by_code.get(c, 0.0) + info['amount']
                        fumi_details_by_code.setdefault(c, []).append({
                            'module': 'Fumigación Foliar',
                            'program': program_label,
                            'crop_name': crop,
                            'beds': round(info['beds'], 2),
                            'liters': round(info['liters'], 1),
                            'amount': round_product_amount(info['amount'], info['unit']),
                            'unit': info['unit']
                        })
                        executed_rounds_by_code.setdefault(c, set()).add(ord.round_number)
                else:
                    for ps in ord.products_summary:
                        c = _norm_code(ps.product_code)
                        if not c:
                            continue
                        fumi_by_code[c] = fumi_by_code.get(c, 0.0) + float(ps.total_required_quantity or 0.0)
                        fumi_details_by_code.setdefault(c, []).append({
                            'module': 'Fumigación Foliar',
                            'program': program_label,
                            'crop_name': 'Rotación General',
                            'beds': 0.0,
                            'liters': 0.0,
                            'amount': round_product_amount(ps.total_required_quantity, ps.dose_unit),
                            'unit': ps.dose_unit
                        })
                        executed_rounds_by_code.setdefault(c, set()).add(ord.round_number)

        # 2. Extras / Manchas / Drench / Trichos / Compras Adicionales
        drench_by_code = {}
        drench_details_by_code = {}
        trichos_by_code = {}
        trichos_details_by_code = {}
        purchase_extra_details_by_code = {}

        add_apps = AdditionalApplication.query.filter_by(week=week).all()
        for a in add_apps:
            c = _norm_code(a.product_code)
            if not c:
                continue
            app_type = (a.application_type or 'FUMIGACION').strip().upper()
            amt = float(a.total_product or 0.0)
            u = a.dose_unit or 'CC'
            beds = float(a.standard_beds or 0.0)
            liters = float(a.total_liters or 0.0)
            crop = (a.crop_name or 'Extra').strip()

            if app_type == 'COMPRA_ADICIONAL':
                # Es un refuerzo de compra adicional, NO una fumigación ya ejecutada
                purchase_extra_details_by_code.setdefault(c, []).append({
                    'module': 'Compra Adicional (Pedido)',
                    'program': f"Adicional ({a.reason or 'Refuerzo de Compra'})",
                    'crop_name': crop,
                    'beds': round(beds, 2) if beds else None,
                    'liters': round(liters, 1) if liters else None,
                    'amount': round_product_amount(amt, u),
                    'unit': u
                })
                continue

            detail_entry = {
                'module': 'Drench Radicular' if app_type == 'DRENCH' else ('Trichos Biológicos' if app_type == 'TRICHO' else 'Mancha / Extra'),
                'program': f"Mancha Bloque {a.block_name} ({a.reason or 'Adicional'})",
                'crop_name': crop,
                'beds': round(beds, 2),
                'liters': round(liters, 1),
                'amount': round_product_amount(amt, u),
                'unit': u
            }
            if app_type == 'DRENCH':
                drench_by_code[c] = drench_by_code.get(c, 0.0) + amt
                drench_details_by_code.setdefault(c, []).append(detail_entry)
            elif app_type == 'TRICHO':
                trichos_by_code[c] = trichos_by_code.get(c, 0.0) + amt
                trichos_details_by_code.setdefault(c, []).append(detail_entry)
            else:
                fumi_by_code[c] = fumi_by_code.get(c, 0.0) + amt
                fumi_details_by_code.setdefault(c, []).append(detail_entry)

        # 2b. Programas Externos con Químicos (Fertilización: Trichos, Sólidos/Moshe/Alcaplant, Presiembras, y futuros módulos)
        is_order_approved = bool(req and req.status in ('APROBADO', 'APROBADA'))
        # Si no hay requisición todavía (ej. semana histórica o solo Trichos sin orden formal),
        # considerar ejecutado lo oficial solo si la semana ya no es futura.
        if not req:
            try:
                w_parts = week.split('-')
                cur_iso = datetime.date.today().isocalendar()
                is_future_w = len(w_parts) == 2 and (int(w_parts[0]), int(w_parts[1])) > (cur_iso[0], cur_iso[1])
            except Exception:
                is_future_w = False
            is_order_approved = not is_future_w

        ext_demand = cls._collect_external_program_demands(
            week,
            preloaded_products=all_prods_list,
            order_approved=is_order_approved
        )
        ext_planned_totals = ext_demand.get('planned_totals', {})
        ext_exec = ext_demand.get('executed_by_cat', {})
        ext_details_by_code = ext_demand.get('details_by_code', {})
        presiembra_by_code = {}

        for c, qty in ext_exec.get('DRENCH', {}).items():
            drench_by_code[c] = drench_by_code.get(c, 0.0) + qty
        for c, qty in ext_exec.get('TRICHOS', {}).items():
            trichos_by_code[c] = trichos_by_code.get(c, 0.0) + qty
        for c, qty in ext_exec.get('PRESIEMBRA', {}).items():
            presiembra_by_code[c] = presiembra_by_code.get(c, 0.0) + qty

        # 3. Planned details from active Rotation Rounds (respetando Mesa de Calibración editada)
        planned_details_by_code = {}
        if rotation:
            rev_by_round = {}
            if rotation.review_data_by_round_json:
                try:
                    rev_by_round = json.loads(rotation.review_data_by_round_json) or {}
                except Exception:
                    rev_by_round = {}
            draft_review_segs = None
            if not rev_by_round and rotation.review_data_json:
                try:
                    draft_review_segs = json.loads(rotation.review_data_json)
                except Exception:
                    draft_review_segs = None

            for r in rotation.rounds:
                custom_segs = rev_by_round.get(str(r.id)) if rev_by_round else draft_review_segs
                try:
                    calc = CalculationEngine.calculate_round(r, custom_review_segments=custom_segs)
                    segs = calc.get('segments', [])
                except Exception:
                    segs = []

                round_crop_map = {}
                for seg in segs:
                    crop_name = (seg.get('crop_name') or 'General').strip()
                    std_beds = float(seg.get('standard_beds') or 0.0)
                    tot_liters = float(seg.get('total_liters') or 0.0)
                    for pd_item in seg.get('products_detail', []):
                        p_code = _norm_code(pd_item.get('product_code'))
                        if not p_code:
                            continue
                        if r.round_number in executed_rounds_by_code.get(p_code, set()):
                            continue
                        u = pd_item.get('dose_unit') or 'CC'
                        key = (p_code, crop_name)
                        if key not in round_crop_map:
                            round_crop_map[key] = {'beds': 0.0, 'liters': 0.0, 'amount': 0.0, 'unit': u}
                        round_crop_map[key]['beds'] += std_beds
                        round_crop_map[key]['liters'] += tot_liters
                        round_crop_map[key]['amount'] += float(pd_item.get('product_amount') or 0.0)

                if round_crop_map:
                    for (p_code, crop_name), info in round_crop_map.items():
                        planned_details_by_code.setdefault(p_code, []).append({
                            'module': f"Planificación Fumigación (Pendiente Vuelta {r.round_number})",
                            'program': f"Vuelta {r.round_number} ({r.scheduled_day or 'Programado'})",
                            'crop_name': crop_name,
                            'beds': round(info['beds'], 2) if info['beds'] else None,
                            'liters': round(info['liters'], 1) if info['liters'] else None,
                            'amount': round_product_amount(info['amount'], info['unit']),
                            'unit': info['unit']
                        })
                else:
                    # Fallback solo si la vuelta no tiene segmentos proyectados aún
                    seen_fb = set()
                    for it in r.items:
                        p = it.product
                        p_code = _norm_code(p.code if p else '')
                        if not p_code or r.round_number in executed_rounds_by_code.get(p_code, set()):
                            continue
                        crop_name = (it.crop_name or 'General').strip()
                        fb_key = (p_code, crop_name.upper())
                        if fb_key in seen_fb:
                            continue
                        seen_fb.add(fb_key)
                        u = it.dose_unit or (p.unit if p else 'CC')
                        f_amt = forecast_by_code[p_code]['quantity_forecast'] if p_code in forecast_by_code else 0.0
                        if f_amt > 0:
                            planned_details_by_code.setdefault(p_code, []).append({
                                'module': f"Planificación Fumigación (Pendiente Vuelta {r.round_number})",
                                'program': f"Vuelta {r.round_number} ({r.scheduled_day or 'Programado'})",
                                'crop_name': crop_name,
                                'beds': None,
                                'liters': None,
                                'amount': round_product_amount(f_amt, u),
                                'unit': u
                            })

        # 3b. Holguras / Presupuesto guardadas en la Requisición
        budget_details_by_code = {}
        if req and req.budget_adjustments_json and rotation:
            try:
                b_adjs = json.loads(req.budget_adjustments_json)
            except Exception:
                b_adjs = []
            for adj in b_adjs:
                crop_name = (adj.get('crop_name') or '').strip()
                stage = (adj.get('stage') or 'VEGETATIVO').strip().upper()
                try:
                    beds = float(adj.get('beds', 0) or 0)
                    l_bed = float(adj.get('liters_per_bed', 0) or 0)
                except (ValueError, TypeError):
                    beds, l_bed = 0.0, 0.0
                if not crop_name or beds <= 0:
                    continue
                if l_bed <= 0:
                    l_bed = 3.0 if 'VEG' in stage else 7.0
                for r in rotation.rounds:
                    r_items = [it for it in r.items if (it.crop_name or '').strip().upper() == crop_name.upper()]
                    s_items = [it for it in r_items if (it.phenological_stage or '').strip().upper() == stage]
                    t_items = s_items if s_items else r_items
                    if not t_items:
                        continue
                    r_lits = beds * l_bed
                    for item in t_items:
                        if not item.product:
                            continue
                        p_code = _norm_code(item.product.code)
                        u = item.dose_unit or item.product.unit or 'CC'
                        amt = float(item.dose_applied or 0.0) * r_lits
                        if amt > 0:
                            budget_details_by_code.setdefault(p_code, []).append({
                                'module': 'Holgura / Presupuesto',
                                'program': f"Vuelta {r.round_number} ({adj.get('reason') or 'Presupuesto'})",
                                'crop_name': f"{crop_name} ({stage})",
                                'beds': round(beds, 2),
                                'liters': round(r_lits, 1),
                                'amount': round_product_amount(amt, u),
                                'unit': u
                            })

        # Combine all normalized codes
        all_codes = sorted(set(
            list(forecast_by_code.keys()) +
            list(fumi_by_code.keys()) +
            list(drench_by_code.keys()) +
            list(trichos_by_code.keys()) +
            list(presiembra_by_code.keys()) +
            list(ext_planned_totals.keys()) +
            list(ext_details_by_code.keys()) +
            list(planned_details_by_code.keys()) +
            list(purchase_extra_details_by_code.keys())
        ))

        pivot_rows = []
        for code in all_codes:
            f_entry = forecast_by_code.get(code)
            f_item = f_entry['item'] if f_entry else None
            ext_info = ext_planned_totals.get(code)
            prod = products_by_code.get(code)

            comm_name = (
                prod.commercial_name if prod and prod.commercial_name else
                (f_item.commercial_name if f_item and f_item.commercial_name else
                 (ext_info['commercial_name'] if ext_info else code))
            )
            unit = (
                prod.unit if prod and prod.unit else
                (f_item.unit if f_item and f_item.unit else
                 (ext_info['dose_unit'] if ext_info else 'CC'))
            )

            qty_forecast = f_entry['quantity_forecast'] if f_entry else 0.0
            # Si aún no hay requisición guardada pero sí programas externos proyectados, reflejar el proyectado
            if not req and ext_info:
                qty_forecast = ext_info['quantity']

            qty_fumi = fumi_by_code.get(code, 0.0)
            qty_drench = drench_by_code.get(code, 0.0)
            qty_trichos = trichos_by_code.get(code, 0.0)
            qty_presiembra = presiembra_by_code.get(code, 0.0)

            qty_forecast_r = round_product_amount(qty_forecast, unit)
            qty_fumi_r = round_product_amount(qty_fumi, unit)
            qty_drench_r = round_product_amount(qty_drench, unit)
            qty_trichos_r = round_product_amount(qty_trichos, unit)
            qty_presiembra_r = round_product_amount(qty_presiembra, unit)
            total_real_r = round_product_amount(qty_fumi_r + qty_drench_r + qty_trichos_r + qty_presiembra_r, unit)

            if qty_forecast_r > total_real_r + 1e-6:
                diff_type = 'SUPERAVIT'
                diff_val = round_product_amount(qty_forecast_r - total_real_r, unit)
                diff_display = f"+{diff_val}"
                diff_badge_text = f"+{diff_val} (Sobra)"
                diff_cell_class = 'diff-cell-superavit'
                status_label = f'SUPERÁVIT (+{diff_val} {unit})'
            elif total_real_r > qty_forecast_r + 1e-6:
                diff_type = 'DEFICIT'
                diff_val = round_product_amount(total_real_r - qty_forecast_r, unit)
                diff_display = f"-{diff_val}"
                diff_badge_text = f"-{diff_val} (Falta)"
                diff_cell_class = 'diff-cell-deficit'
                status_label = f'DÉFICIT (-{diff_val} {unit})'
            else:
                diff_type = 'EXACTO'
                diff_val = 0.0
                diff_display = "0.0"
                diff_badge_text = "0.0 (Exacto)"
                diff_cell_class = 'diff-cell-neutral'
                status_label = 'EXACTO (0.0)'

            # Details list for dynamic child expansion [+]
            details_list = (
                fumi_details_by_code.get(code, []) +
                drench_details_by_code.get(code, []) +
                trichos_details_by_code.get(code, []) +
                ext_details_by_code.get(code, []) +
                planned_details_by_code.get(code, []) +
                budget_details_by_code.get(code, []) +
                purchase_extra_details_by_code.get(code, [])
            )

            # Garantía de trazabilidad: si un producto quedó congelado en una Orden APROBADA pero luego fue
            # retirado o cambiado en los programas actuales, indicarlo explícitamente con su ID de orden.
            if not details_list and qty_forecast > 0:
                req_id_txt = f"Req #{req.id}" if req else "Proyectado"
                req_status = (req.status if req else 'PROYECTADO')
                notes_txt = f" • {f_item.notes}" if (f_item and getattr(f_item, 'notes', None)) else ""
                pest_txt = (f_item.pest if (f_item and f_item.pest) else (prod.pest if prod and prod.pest else 'Producto retirado de rotación actual'))
                details_list.append({
                    'module': 'Orden Congelada (No en programas actuales)' if req_status in ('APROBADO', 'APROBADA') else 'Orden de Compra (Requisición)',
                    'program': f"{req_id_txt} ({req_status}){notes_txt}",
                    'crop_name': pest_txt,
                    'beds': None,
                    'liters': None,
                    'amount': round_product_amount(qty_forecast, unit),
                    'unit': unit
                })

            details_list.sort(key=lambda x: (x.get('module', ''), x.get('program', ''), x.get('crop_name', '')))

            # Etiquetas de módulo para filtrado rápido en la vista
            row_programs = set()
            if qty_fumi > 0 or planned_details_by_code.get(code):
                row_programs.add('FUMIGACION')
            if qty_drench > 0 or (ext_info and ext_info.get('category') == 'DRENCH'):
                row_programs.add('DRENCH')
            if qty_trichos > 0 or (ext_info and ext_info.get('category') == 'TRICHOS'):
                row_programs.add('TRICHOS')
            if qty_presiembra > 0 or (ext_info and ext_info.get('category') == 'PRESIEMBRA'):
                row_programs.add('PRESIEMBRA')
            if purchase_extra_details_by_code.get(code):
                row_programs.add('ADICIONAL')
            if not row_programs:
                row_programs.add('FUMIGACION')

            pivot_rows.append({
                'product_code': code,
                'commercial_name': comm_name,
                'unit': unit,
                'quantity_forecast': qty_forecast_r,
                'quantity_fumigacion': qty_fumi_r,
                'quantity_drench': qty_drench_r,
                'quantity_trichos': qty_trichos_r,
                'quantity_presiembra': qty_presiembra_r,
                'total_real': total_real_r,
                'difference': diff_val,
                'diff_type': diff_type,
                'diff_display': diff_display,
                'diff_badge_text': diff_badge_text,
                'diff_cell_class': diff_cell_class,
                'status_label': status_label,
                'programs': sorted(row_programs),
                'details': details_list
            })

        total_forecast = sum(r['quantity_forecast'] for r in pivot_rows)
        total_fumi = sum(r['quantity_fumigacion'] for r in pivot_rows)
        total_drench = sum(r['quantity_drench'] for r in pivot_rows)
        total_trichos = sum(r['quantity_trichos'] for r in pivot_rows)
        total_presiembra = sum(r['quantity_presiembra'] for r in pivot_rows)
        total_real_all = sum(r['total_real'] for r in pivot_rows)

        return {
            'week': week,
            'rotation': rotation,
            'requisition': req,
            'rows': pivot_rows,
            'totals': {
                'total_forecast': round(total_forecast, 2),
                'total_fumigacion': round(total_fumi, 2),
                'total_drench': round(total_drench, 2),
                'total_trichos': round(total_trichos, 2),
                'total_presiembra': round(total_presiembra, 2),
                'total_real': round(total_real_all, 2)
            }
        }

    @classmethod
    def sync_with_final_orders(cls, rotation_id: int):
        """
        Synchronizes the Requisition model with the latest state of orders and extras.
        """
        data = cls.get_comparison_data(rotation_id)
        req = data['requisition']

        for row in data['rows']:
            it = RequisitionItem.query.filter_by(requisition_id=req.id, product_code=row['product_code']).first()
            if it:
                it.quantity_final = row['total_real']
                it.difference = row['difference']
            else:
                prod = Product.query.filter_by(code=row['product_code']).first()
                new_it = RequisitionItem(
                    requisition_id=req.id,
                    product_id=prod.id if prod else None,
                    product_code=row['product_code'],
                    commercial_name=row['commercial_name'],
                    average_dose=prod.dose_fumigation if prod else 0.0,
                    unit=row['unit'],
                    quantity_forecast=row['quantity_forecast'],
                    quantity_final=row['total_real'],
                    difference=row['difference'],
                    pest=row['pest']
                )
                db.session.add(new_it)

        # Only advance to VALIDADO if not already officially approved in Compras
        if req.status not in ('APROBADO', 'APROBADA'):
            req.status = "VALIDADO"
        db.session.commit()
        return req

    @staticmethod
    def export_requisition_to_excel(req_obj) -> io.BytesIO:
        """
        Exports the consolidated multi-module purchase requisition (Fumigación + Drench/Sólidos + Trichos)
        and full itemized breakdown by program/crop to an Excel workbook (.xlsx).
        Sheet 1: Comparativa_<week> (consolidado de todos los módulos)
        Sheet 2: Desglose_Por_Programa (todo el detalle del [+])
        """
        from openpyxl.styles import PatternFill, Font, Alignment

        pivot_data = RequisitionService.get_consolidated_pivot_data(req_obj.week, requisition=req_obj)

        rows_comp = []
        rows_det = []
        for r in pivot_data['rows']:
            u = r['unit']
            is_int = is_integer_unit(u)
            rows_comp.append({
                'PRODUCTO QUÍMICO': r['product_code'],
                'NOMBRE COMERCIAL': r['commercial_name'],
                'UNIDAD': r['unit'],
                'PROGRAMAS': ', '.join(r.get('programs') or []),
                'COMPRADO (15 DÍAS)': int(round(r['quantity_forecast'])) if is_int else round(r['quantity_forecast'], 2),
                'FUMIGACIÓN': int(round(r['quantity_fumigacion'])) if is_int else round(r['quantity_fumigacion'], 2),
                'DRENCH / SÓLIDOS': int(round(r['quantity_drench'])) if is_int else round(r['quantity_drench'], 2),
                'TRICHOS': int(round(r['quantity_trichos'])) if is_int else round(r['quantity_trichos'], 2),
                'PRESIEMBRA': int(round(r.get('quantity_presiembra', 0.0))) if is_int else round(r.get('quantity_presiembra', 0.0), 2),
                'TOTAL EJECUTANDO': int(round(r['total_real'])) if is_int else round(r['total_real'], 2),
                'DIFERENCIA': r['diff_display']
            })
            for d in r.get('details', []):
                du = d.get('unit') or u
                d_int = is_integer_unit(du)
                amt_val = d.get('amount') or 0.0
                rows_det.append({
                    'CÓDIGO PRODUCTO': r['product_code'],
                    'NOMBRE COMERCIAL': r['commercial_name'],
                    'MÓDULO / ORIGEN': d.get('module', ''),
                    'PROGRAMA / ORDEN': d.get('program', ''),
                    'CULTIVO / VARIEDAD': d.get('crop_name', ''),
                    'CAMAS STD': d.get('beds') if d.get('beds') is not None else '',
                    'LITROS MEZCLA': d.get('liters') if d.get('liters') is not None else '',
                    'CANTIDAD ASIGNADA': int(round(amt_val)) if d_int else round(amt_val, 2),
                    'UNIDAD': du
                })

        df_comp = pd.DataFrame(rows_comp)
        df_det = pd.DataFrame(rows_det)

        output = io.BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            sheet_comp_name = f"Comparativa_{req_obj.week}"[:31]
            sheet_det_name = "Desglose_Por_Programa"

            df_comp.to_excel(writer, sheet_name=sheet_comp_name, index=False)
            df_det.to_excel(writer, sheet_name=sheet_det_name, index=False)

            ws_comp = writer.sheets[sheet_comp_name]
            ws_det = writer.sheets[sheet_det_name]

            fill_superavit = PatternFill(start_color="22C55E", end_color="22C55E", fill_type="solid")
            fill_deficit = PatternFill(start_color="EF4444", end_color="EF4444", fill_type="solid")
            font_white = Font(color="FFFFFF", bold=True)
            font_header = Font(color="FFFFFF", bold=True)
            fill_header = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")

            for col_idx in range(1, len(df_comp.columns) + 1):
                cell = ws_comp.cell(row=1, column=col_idx)
                cell.fill = fill_header
                cell.font = font_header
                cell.alignment = Alignment(horizontal="center")

            diff_col_idx = len(df_comp.columns)
            for row_idx, r in enumerate(pivot_data['rows'], start=2):
                diff_cell = ws_comp.cell(row=row_idx, column=diff_col_idx)
                if r['diff_type'] == 'SUPERAVIT':
                    diff_cell.fill = fill_superavit
                    diff_cell.font = font_white
                elif r['diff_type'] == 'DEFICIT':
                    diff_cell.fill = fill_deficit
                    diff_cell.font = font_white

            for col in ws_comp.columns:
                max_len = max(len(str(cell.value or '')) for cell in col)
                col_letter = col[0].column_letter
                ws_comp.column_dimensions[col_letter].width = max(min(max_len + 3, 42), 14)

            for col_idx in range(1, len(df_det.columns) + 1):
                cell = ws_det.cell(row=1, column=col_idx)
                cell.fill = fill_header
                cell.font = font_header
                cell.alignment = Alignment(horizontal="center")

            for col in ws_det.columns:
                max_len = max(len(str(cell.value or '')) for cell in col)
                col_letter = col[0].column_letter
                ws_det.column_dimensions[col_letter].width = max(min(max_len + 3, 45), 14)

        output.seek(0)
        return output

    @classmethod
    def recalculate_with_budget(cls, requisition_id: int, budget_adjustments: list):
        """
        Recalcula la requisición consolidando Fumigación + Holguras de Presupuesto +
        Programas de Fertilización (Trichos/Sólidos/Presiembras) + Compras Adicionales.
        """
        requisition = Requisition.query.get_or_404(requisition_id)
        rotation = Rotation.query.get(requisition.rotation_id) if requisition.rotation_id else None
        return cls._rebuild_requisition_items(
            requisition,
            rotation=rotation,
            budget_adjustments=budget_adjustments
        )
