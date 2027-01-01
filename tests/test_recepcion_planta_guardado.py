import os
import sys
import unittest
from flask import Flask

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.extensions import db
from app.shared.models import User, AuditLog  # noqa: F401
from app.modules.recepcion_planta import recepcion_planta_bp
from app.modules.recepcion_planta.models import (
    RecepcionGuia,
    RecepcionEvaluacionVariedad,
    RecepcionCalificacionParametro,
    RecepcionParametroCatalogo,
    calcular_semana_comercial,
    fecha_actual_local,
)
from app.modules.recepcion_planta.services.catalog_service import asegurar_semilla_catalogos


class TestRecepcionPlantaGuardado(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config['TESTING'] = True
        self.app.config['SECRET_KEY'] = 'test-secret'
        self.app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
        self.app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
        self.app.config['WTF_CSRF_ENABLED'] = False

        db.init_app(self.app)
        self.app.register_blueprint(recepcion_planta_bp, url_prefix='/recepcion-planta')

        with self.app.app_context():
            db.create_all()
            asegurar_semilla_catalogos()

            admin = User(
                username='admin_test',
                password_hash='x',
                full_name='Admin Test',
                role='ADMIN',
                permissions_json='["recepcion_planta", "calidad_planta"]',
                is_active=True,
            )
            calidad = User(
                username='calidad_test',
                password_hash='x',
                full_name='Calidad Test',
                role='USUARIO',
                permissions_json='["calidad_planta"]',
                is_active=True,
            )
            db.session.add_all([admin, calidad])
            db.session.commit()
            self.admin_id = admin.id
            self.calidad_id = calidad.id
            self.param_codes = [
                p.codigo
                for p in RecepcionParametroCatalogo.query.filter_by(activo=True).order_by(RecepcionParametroCatalogo.orden.asc()).all()
            ]

        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def _login(self, user_id, username, role):
        with self.client.session_transaction() as sess:
            sess['user_id'] = user_id
            sess['username'] = username
            sess['role'] = role

    def test_flujo_completo_concurrencia_y_validaciones(self):
        self.assertGreaterEqual(len(self.param_codes), 4)
        p0, p1, p2, p3 = self.param_codes[0], self.param_codes[1], self.param_codes[2], self.param_codes[3]
        hoy_obj = fecha_actual_local()
        hoy_iso = hoy_obj.isoformat()
        sem_hoy = calcular_semana_comercial(hoy_obj)

        # 1. Descargue / Admin crea guía con 3 variedades -> todos los puntajes deben iniciar en 0
        self._login(self.admin_id, 'admin_test', 'ADMIN')
        resp = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'origen_guardado': 'DESCARGUE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Descargador Test',
            'responsable_descargue': 'Descargador Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [
                {'variedad': 'VAR_MAL', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'tipo_contenedor': 'BANDEJA'},
                {'variedad': 'VAR_B', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'tipo_contenedor': 'BANDEJA'},
                {'variedad': 'VAR_C', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'tipo_contenedor': 'BANDEJA'},
            ],
        })
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()
        self.assertTrue(data['ok'])
        guia_id = data['recepcion_id']

        for v in data['recepcion']['variedades']:
            for p in v['parametros']:
                self.assertEqual(p['puntaje'], 0, f"Parámetro {p['codigo']} de {v['variedad']} debió iniciar en 0")

        # 2. Calidad guarda avance parcial en VAR_B (solo p0=3, p1=2 con 2 plantas afectadas)
        self._login(self.calidad_id, 'calidad_test', 'USER')
        params_var_b = {c: {'puntaje': 0, 'marcado': False, 'plantas_afectadas': 0, 'observacion': ''} for c in self.param_codes}
        params_var_b[p0] = {'puntaje': 3, 'marcado': True, 'plantas_afectadas': 0, 'observacion': ''}
        params_var_b[p1] = {'puntaje': 2, 'marcado': True, 'plantas_afectadas': 2, 'observacion': 'Daño leve'}

        resp2 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': guia_id,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': True,
            'origen_guardado': 'CALIDAD_AVANCE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Calidad Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [
                {
                    'variedad': 'VAR_B',
                    'producto_maestro': 'HYPERICUM',
                    'plantas_recibidas': 999999,  # Calidad no debe poder alterar conteos físicos
                    'contenedores_recibidos': 999,
                    'tipo_contenedor': 'BANDEJA',
                    'parametros': params_var_b,
                }
            ],
        })
        self.assertEqual(resp2.status_code, 200, resp2.get_data(as_text=True))
        d2 = resp2.get_json()
        vars_map = {v['variedad']: v for v in d2['recepcion']['variedades']}
        self.assertEqual(set(vars_map.keys()), {'VAR_MAL', 'VAR_B', 'VAR_C'})
        # Conteo físico blindado
        self.assertEqual(vars_map['VAR_B']['plantas_recibidas'], 1000)
        # Puntajes de VAR_B guardados con precisión y los no marcados en 0
        vb_params = {p['codigo']: p for p in vars_map['VAR_B']['parametros']}
        self.assertEqual(vb_params[p0]['puntaje'], 3)
        self.assertEqual(vb_params[p1]['puntaje'], 2)
        self.assertEqual(vb_params[p1]['plantas_afectadas'], 2)
        self.assertEqual(vb_params[p2]['puntaje'], 0)
        # VAR_MAL y VAR_C NO deben haber quedado en 3 (check verde)
        for v_sin_tocar in ('VAR_MAL', 'VAR_C'):
            for p in vars_map[v_sin_tocar]['parametros']:
                self.assertEqual(p['puntaje'], 0, f"{v_sin_tocar}.{p['codigo']} NO debió rellenarse con 3")

        # 2b. Calidad también guarda un avance en VAR_MAL para probar migración al renombrar
        params_var_mal = {c: {'puntaje': 0, 'marcado': False, 'plantas_afectadas': 0, 'observacion': ''} for c in self.param_codes}
        params_var_mal[p0] = {'puntaje': 1, 'marcado': True, 'plantas_afectadas': 5, 'observacion': 'Raíz seca'}
        resp2b = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': guia_id,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': True,
            'origen_guardado': 'CALIDAD_AVANCE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Calidad Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [{'variedad': 'VAR_MAL', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_var_mal}],
        })
        self.assertEqual(resp2b.status_code, 200)

        # 2c. Simular rescate multi-variedad con internet intermitente: Calidad sube 2 variedades pendientes
        # juntas en CALIDAD_AVANCE (VAR_B y VAR_MAL) -> VAR_C debe seguir intacta en 0 (jamás rellenada con 3).
        params_var_b[p2] = {'puntaje': 3, 'marcado': True, 'plantas_afectadas': 0, 'observacion': ''}
        resp2c = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': guia_id,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': True,
            'origen_guardado': 'CALIDAD_AVANCE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Calidad Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [
                {'variedad': 'VAR_B', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_var_b},
                {'variedad': 'VAR_MAL', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_var_mal},
            ],
        })
        self.assertEqual(resp2c.status_code, 200, resp2c.get_data(as_text=True))
        vars_map2c = {v['variedad']: v for v in resp2c.get_json()['recepcion']['variedades']}
        self.assertEqual({p['codigo']: p['puntaje'] for p in vars_map2c['VAR_B']['parametros']}[p2], 3)
        self.assertEqual({p['codigo']: p['puntaje'] for p in vars_map2c['VAR_MAL']['parametros']}[p0], 1)
        for p in vars_map2c['VAR_C']['parametros']:
            self.assertEqual(p['puntaje'], 0, "VAR_C no tocada debe seguir en 0")
        params_var_b[p2] = {'puntaje': 0, 'marcado': False, 'plantas_afectadas': 0, 'observacion': ''}

        # 3. Calidad intenta guardar avance poniendo plantas_afectadas=4 pero SIN elegir 1, 2 o 3 -> debe rechazar (400)
        params_incompleto = dict(params_var_b)
        params_incompleto[p2] = {'puntaje': 0, 'marcado': False, 'plantas_afectadas': 4, 'observacion': ''}
        resp3 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': guia_id,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': True,
            'origen_guardado': 'CALIDAD_AVANCE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Calidad Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [{'variedad': 'VAR_B', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_incompleto}],
        })
        self.assertEqual(resp3.status_code, 400)
        self.assertTrue(resp3.get_json().get('falta_puntaje'))

        # 4. Admin edita la guía desde Borrador (parametros vacíos, estado_flujo=EN_CONTEO) y renombra VAR_MAL -> VAR_BIEN
        self._login(self.admin_id, 'admin_test', 'ADMIN')
        resp4 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': None,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': False,
            'origen_guardado': 'EDICION_BORRADOR',
            'estado_flujo': 'EN_CONTEO',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Admin Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [
                {'variedad': 'VAR_BIEN', 'variedad_original': 'VAR_MAL', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': {}},
                {'variedad': 'VAR_B', 'variedad_original': 'VAR_B', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': {}},
                {'variedad': 'VAR_C', 'variedad_original': 'VAR_C', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': {}},
            ],
        })
        self.assertEqual(resp4.status_code, 200, resp4.get_data(as_text=True))
        d4 = resp4.get_json()
        # No debe bajar a EN_CONTEO
        self.assertEqual(d4['recepcion']['estado_flujo'], 'VALIDADO_DESCARGUE')
        vars_map4 = {v['variedad']: v for v in d4['recepcion']['variedades']}
        self.assertEqual(set(vars_map4.keys()), {'VAR_BIEN', 'VAR_B', 'VAR_C'})
        # VAR_B debe conservar sus calificaciones intactas!
        vb4 = {p['codigo']: p for p in vars_map4['VAR_B']['parametros']}
        self.assertEqual(vb4[p0]['puntaje'], 3)
        self.assertEqual(vb4[p1]['puntaje'], 2)
        self.assertEqual(vb4[p1]['plantas_afectadas'], 2)
        self.assertEqual(vb4[p1]['observacion'], 'Daño leve')
        self.assertEqual(vb4[p2]['puntaje'], 3)
        self.assertEqual(vb4[p3]['puntaje'], 0)
        # VAR_BIEN debe haber heredado la calificación de VAR_MAL!
        vbien4 = {p['codigo']: p for p in vars_map4['VAR_BIEN']['parametros']}
        self.assertEqual(vbien4[p0]['puntaje'], 1)
        self.assertEqual(vbien4[p0]['plantas_afectadas'], 5)
        self.assertEqual(vbien4[p0]['observacion'], 'Raíz seca')
        # VAR_C sigue en 0 (sin rellenar con 3)
        for p in vars_map4['VAR_C']['parametros']:
            self.assertEqual(p['puntaje'], 0)

        # 5. Calidad (con pantalla vieja) intenta guardar avance de VAR_MAL -> debe recibir 409 conflicto_edicion
        self._login(self.calidad_id, 'calidad_test', 'USER')
        resp5 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': guia_id,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': True,
            'origen_guardado': 'CALIDAD_AVANCE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Calidad Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [{'variedad': 'VAR_MAL', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_var_mal}],
        })
        self.assertEqual(resp5.status_code, 409)
        self.assertTrue(resp5.get_json().get('conflicto_edicion'))

        # 6. Calidad intenta finalizar COMPLETADA con parámetros en 0 -> debe rechazar (400)
        resp6 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': guia_id,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': False,
            'origen_guardado': 'CALIDAD_COMPLETAR',
            'estado_flujo': 'COMPLETADA',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Calidad Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [
                {'variedad': 'VAR_BIEN', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_var_mal},
                {'variedad': 'VAR_B', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_var_b},
                {'variedad': 'VAR_C', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': {}},
            ],
        })
        self.assertEqual(resp6.status_code, 400)
        self.assertTrue(resp6.get_json().get('faltan_parametros'))

        # 7. Calidad completa TODOS los parámetros (1/2/3) en las 3 variedades y finaliza -> 200 COMPLETADA
        params_completos = {c: {'puntaje': 3, 'marcado': True, 'plantas_afectadas': 0, 'observacion': ''} for c in self.param_codes}
        resp7 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_id': guia_id,
            'recepcion_ids_por_pm': {'HYPERICUM': guia_id},
            'preservar_variedades_previas': False,
            'origen_guardado': 'CALIDAD_COMPLETAR',
            'estado_flujo': 'COMPLETADA',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Calidad Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-TEST-001',
            'numero_factura': 'FAC-999',
            'variedades': [
                {'variedad': 'VAR_BIEN', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_completos},
                {'variedad': 'VAR_B', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_completos},
                {'variedad': 'VAR_C', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10, 'parametros': params_completos},
            ],
        })
        self.assertEqual(resp7.status_code, 200, resp7.get_data(as_text=True))
        d7 = resp7.get_json()
        self.assertEqual(d7['recepcion']['estado_flujo'], 'COMPLETADA')
        self.assertEqual(len(d7['recepcion']['variedades']), 3)

    def test_fusion_provisional_entre_productos_maestros(self):
        from app.modules.recepcion_planta.models import (
            RecepcionProductoMaestro,
            RecepcionVariedadCatalogo,
            RecepcionVariedadAlias,
        )
        hoy_obj = fecha_actual_local()
        hoy_iso = hoy_obj.isoformat()
        sem_hoy = calcular_semana_comercial(hoy_obj)

        with self.app.app_context():
            pm_hyp = RecepcionProductoMaestro.query.filter_by(nombre='HYPERICUM').first()
            if not pm_hyp:
                pm_hyp = RecepcionProductoMaestro(nombre='HYPERICUM', activo=True)
                db.session.add(pm_hyp)
            pm_pn = RecepcionProductoMaestro.query.filter_by(nombre='PROD.NUEVOS').first()
            if not pm_pn:
                pm_pn = RecepcionProductoMaestro(nombre='PROD.NUEVOS', activo=True)
                db.session.add(pm_pn)
            db.session.flush()

            v_triumph = RecepcionVariedadCatalogo.query.filter_by(producto_maestro_id=pm_hyp.id, nombre='MAGICAL TRIUMPH').first()
            if not v_triumph:
                v_triumph = RecepcionVariedadCatalogo(producto_maestro_id=pm_hyp.id, nombre='MAGICAL TRIUMPH', activo=True, es_provisional=False)
                db.session.add(v_triumph)
            v_prov = RecepcionVariedadCatalogo.query.filter_by(producto_maestro_id=pm_hyp.id, nombre='CREAM REVIVAL').first()
            if not v_prov:
                v_prov = RecepcionVariedadCatalogo(producto_maestro_id=pm_hyp.id, nombre='CREAM REVIVAL', activo=True, es_provisional=True)
                db.session.add(v_prov)
            v_oficial = RecepcionVariedadCatalogo.query.filter_by(producto_maestro_id=pm_pn.id, nombre='GREEN REVIVAL').first()
            if not v_oficial:
                v_oficial = RecepcionVariedadCatalogo(producto_maestro_id=pm_pn.id, nombre='GREEN REVIVAL', activo=True, es_provisional=False)
                db.session.add(v_oficial)
            db.session.commit()
            prov_id = v_prov.id
            oficial_id = v_oficial.id

        # 1. Guardar una guía en HYPERICUM con MAGICAL TRIUMPH + CREAM REVIVAL (provisional mal escrita)
        self._login(self.admin_id, 'admin_test', 'ADMIN')
        r_save = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'origen_guardado': 'DESCARGUE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Admin Test',
            'producto_maestro': 'HYPERICUM',
            'codigo_guia': 'GUIA-REV-001',
            'numero_factura': 'FAC-REV-52',
            'variedades': [
                {'variedad': 'MAGICAL TRIUMPH', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 500, 'contenedores_recibidos': 5},
                {'variedad': 'CREAM REVIVAL', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 300, 'contenedores_recibidos': 3},
            ],
        })
        self.assertEqual(r_save.status_code, 200, r_save.get_data(as_text=True))

        # 2. Listar provisionales: debe sugerir GREEN REVIVAL (PROD.NUEVOS) y exponer oficiales_por_pm con PROD.NUEVOS y HYPERICUM
        r_list = self.client.get('/recepcion-planta/api/admin/provisionales/')
        self.assertEqual(r_list.status_code, 200)
        d_list = r_list.get_json()
        self.assertIn('PROD.NUEVOS', d_list['oficiales_por_pm'])
        self.assertIn('HYPERICUM', d_list['oficiales_por_pm'])
        prov_item = next(p for p in d_list['provisionales'] if p['id'] == prov_id)
        sug_nombres = [(s['nombre'], s['producto_maestro']) for s in prov_item['sugerencias_oficiales']]
        self.assertIn(('GREEN REVIVAL', 'PROD.NUEVOS'), sug_nombres)

        # 3. Fusionar CREAM REVIVAL (HYPERICUM) -> GREEN REVIVAL (PROD.NUEVOS)
        r_fus = self.client.post('/recepcion-planta/api/admin/provisionales/oficializar/', json={
            'provisional_id': prov_id,
            'accion': 'fusionar',
            'variedad_oficial_id': oficial_id,
        })
        self.assertEqual(r_fus.status_code, 200, r_fus.get_data(as_text=True))
        d_fus = r_fus.get_json()
        self.assertEqual(d_fus['evaluaciones_migradas'], 1)
        self.assertEqual(d_fus['guias_movidas_pm'], 1)

        with self.app.app_context():
            g_hyp = RecepcionGuia.query.filter_by(producto_maestro='HYPERICUM').first()
            g_pn = RecepcionGuia.query.filter_by(producto_maestro='PROD.NUEVOS').first()
            self.assertIsNotNone(g_hyp)
            self.assertIsNotNone(g_pn)
            self.assertEqual([v.variedad for v in g_hyp.variedades], ['MAGICAL TRIUMPH'])
            self.assertEqual([v.variedad for v in g_pn.variedades], ['GREEN REVIVAL'])
            self.assertEqual(g_pn.variedades[0].plantas_recibidas, 300)
            alias = RecepcionVariedadAlias.query.filter_by(alias_nombre='CREAM REVIVAL').first()
            self.assertIsNotNone(alias)
            self.assertEqual(alias.variedad_oficial_nombre, 'GREEN REVIVAL')
            self.assertEqual(alias.producto_maestro_nombre, 'PROD.NUEVOS')

    def test_editar_reasignar_provisional_y_limpiar_guia_huerfana(self):
        from app.modules.recepcion_planta.models import (
            RecepcionProductoMaestro,
            RecepcionVariedadCatalogo,
        )
        hoy_obj = fecha_actual_local()
        hoy_iso = hoy_obj.isoformat()
        sem_hoy = calcular_semana_comercial(hoy_obj)

        with self.app.app_context():
            pm_hyp = RecepcionProductoMaestro.query.filter_by(nombre='HYPERICUM').first()
            if not pm_hyp:
                pm_hyp = RecepcionProductoMaestro(nombre='HYPERICUM', activo=True)
                db.session.add(pm_hyp)
            pm_pn = RecepcionProductoMaestro.query.filter_by(nombre='PROD.NUEVOS').first()
            if not pm_pn:
                pm_pn = RecepcionProductoMaestro(nombre='PROD.NUEVOS', activo=True)
                db.session.add(pm_pn)
            db.session.flush()

            v_inf1 = RecepcionVariedadCatalogo(producto_maestro_id=pm_hyp.id, nombre='INF-01', activo=True, es_provisional=True)
            v_inf2 = RecepcionVariedadCatalogo(producto_maestro_id=pm_hyp.id, nombre='INF-02', activo=True, es_provisional=True)
            v_inf3 = RecepcionVariedadCatalogo(producto_maestro_id=pm_pn.id, nombre='INF-03', activo=True, es_provisional=True)
            db.session.add_all([v_inf1, v_inf2, v_inf3])
            db.session.commit()
            id_inf1, id_inf2 = v_inf1.id, v_inf2.id

        # 1. Factura #2653 entra con INF-01, INF-02 por error en HYPERICUM e INF-03 en PROD.NUEVOS
        self._login(self.admin_id, 'admin_test', 'ADMIN')
        r1 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'origen_guardado': 'DESCARGUE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Admin Test',
            'producto_maestro': 'PROD.NUEVOS',
            'codigo_guia': 'GUIA-2653',
            'numero_factura': '2653',
            'variedades': [
                {'variedad': 'INF-01', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 500, 'contenedores_recibidos': 5},
                {'variedad': 'INF-02', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 500, 'contenedores_recibidos': 5},
                {'variedad': 'INF-03', 'producto_maestro': 'PROD.NUEVOS', 'plantas_recibidas': 1000, 'contenedores_recibidos': 10},
            ],
        })
        self.assertEqual(r1.status_code, 200, r1.get_data(as_text=True))
        ids_pm = r1.get_json()['recepcion_ids_por_pm']
        self.assertIn('HYPERICUM', ids_pm)
        self.assertIn('PROD.NUEVOS', ids_pm)
        id_guia_hyp = ids_pm['HYPERICUM']

        # 2. Admin edita/reasigna INF-01 (corrigiendo nombre a INF-01-CORR) y INF-02 de HYPERICUM -> PROD.NUEVOS
        r_e1 = self.client.post('/recepcion-planta/api/admin/provisionales/editar/', json={
            'provisional_id': id_inf1,
            'nuevo_nombre': 'INF-01-CORR',
            'nuevo_producto_maestro': 'PROD.NUEVOS',
        })
        self.assertEqual(r_e1.status_code, 200, r_e1.get_data(as_text=True))
        self.assertEqual(r_e1.get_json()['guias_movidas_pm'], 1)
        self.assertEqual(r_e1.get_json()['ids_eliminados'], [])

        r_e2 = self.client.post('/recepcion-planta/api/admin/provisionales/editar/', json={
            'provisional_id': id_inf2,
            'nuevo_nombre': 'INF-02',
            'nuevo_producto_maestro': 'PROD.NUEVOS',
        })
        self.assertEqual(r_e2.status_code, 200, r_e2.get_data(as_text=True))
        # Al mover la última variedad de HYPERICUM, la tarjeta vacía de HYPERICUM debe eliminarse automáticamente!
        self.assertIn(id_guia_hyp, r_e2.get_json()['ids_eliminados'])

        with self.app.app_context():
            self.assertIsNone(db.session.get(RecepcionGuia, id_guia_hyp))
            g_pn = RecepcionGuia.query.filter_by(numero_factura='2653', producto_maestro='PROD.NUEVOS').first()
            self.assertIsNotNone(g_pn)
            self.assertEqual(sorted(v.variedad for v in g_pn.variedades), ['INF-01-CORR', 'INF-02', 'INF-03'])
            self.assertEqual(g_pn.total_plantas_recibidas, 2000)

        # 3. También verificar que al editar en borrador y vaciar un PM, la guía huérfana se elimina sola
        r_b1 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'origen_guardado': 'DESCARGUE',
            'estado_flujo': 'VALIDADO_DESCARGUE',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Admin Test',
            'producto_maestro': 'PROD.NUEVOS',
            'codigo_guia': 'GUIA-2654',
            'numero_factura': '2654',
            'variedades': [
                {'variedad': 'VAR-H', 'producto_maestro': 'HYPERICUM', 'plantas_recibidas': 400, 'contenedores_recibidos': 4},
                {'variedad': 'VAR-P', 'producto_maestro': 'PROD.NUEVOS', 'plantas_recibidas': 600, 'contenedores_recibidos': 6},
            ],
        })
        ids_2654 = r_b1.get_json()['recepcion_ids_por_pm']
        r_b2 = self.client.post('/recepcion-planta/api/recepciones/guardar/', json={
            'recepcion_ids_por_pm': ids_2654,
            'preservar_variedades_previas': False,
            'origen_guardado': 'EDICION_BORRADOR',
            'estado_flujo': 'EN_CONTEO',
            'fecha_recepcion': hoy_iso,
            'semana': sem_hoy,
            'responsable': 'Admin Test',
            'producto_maestro': 'PROD.NUEVOS',
            'codigo_guia': 'GUIA-2654',
            'numero_factura': '2654',
            'variedades': [
                {'variedad': 'VAR-H', 'producto_maestro': 'PROD.NUEVOS', 'plantas_recibidas': 400, 'contenedores_recibidos': 4},
                {'variedad': 'VAR-P', 'producto_maestro': 'PROD.NUEVOS', 'plantas_recibidas': 600, 'contenedores_recibidos': 6},
            ],
        })
        self.assertEqual(r_b2.status_code, 200, r_b2.get_data(as_text=True))
        self.assertIn(ids_2654['HYPERICUM'], r_b2.get_json()['ids_eliminados'])

        # 4. Usuario con permiso recepcion_planta (no Admin) puede corregir el nombre de un ensayo (H-20-14-7 -> H20-14-7)
        with self.app.app_context():
            rec_u = User(
                username='recep_test',
                password_hash='x',
                full_name='Recepcion Test',
                role='USUARIO',
                permissions_json='["recepcion_planta"]',
                is_active=True,
            )
            pm_pn = RecepcionProductoMaestro.query.filter_by(nombre='PROD.NUEVOS').first()
            v_typo = RecepcionVariedadCatalogo(producto_maestro_id=pm_pn.id, nombre='H-20-14-7', activo=True, es_provisional=True)
            db.session.add_all([rec_u, v_typo])
            db.session.commit()
            rec_u_id = rec_u.id

        self._login(rec_u_id, 'recep_test', 'USUARIO')
        r_typo = self.client.post('/recepcion-planta/api/admin/provisionales/editar/', json={
            'provisional_nombre': 'H-20-14-7',
            'nuevo_nombre': 'H20-14-7',
            'nuevo_producto_maestro': 'PROD.NUEVOS',
        })
        self.assertEqual(r_typo.status_code, 200, r_typo.get_data(as_text=True))
        self.assertIn('H20-14-7', r_typo.get_json()['maestro_variedades'].get('PROD.NUEVOS', []))


if __name__ == '__main__':
    unittest.main()
