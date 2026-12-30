/* Core API client, router, and helpers for Gestión de Horas (Florsani ERP) */
window.GH = (() => {
    const API_BASE = (window.GH_CONFIG && window.GH_CONFIG.apiBase) || '/gestion-horas/api';
    const views = {};
    let currentView = 'dashboard';

    const TALLOS_POR_MALLA = {
        GYPSOPHILA: 25,
        HYPERICUM: 25,
        VERONICA: 25,
        SOLIDAGO: 25,
        SUNFLOWER: 30,
        EUCALIPTO: 25,
        EUCALITPOS: 25,
    };

    const DENSIDADES = {
        GYPSOPHILA: 600,
        VERONICA: 600,
        HYPERICUM: 1200,
        SOLIDAGO: 600,
        SUNFLOWER: 1350,
    };

    const DIAS_CORTO = ['Dom', 'Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb'];
    const DIAS_LARGO = ['Domingo', 'Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado'];

    function esc(str) {
        return String(str ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function fmtNum(val, dec = 2) {
        const n = Number(val || 0);
        if (Number.isNaN(n)) return '0';
        return n.toLocaleString('es-EC', { minimumFractionDigits: dec, maximumFractionDigits: dec });
    }

    function getLocalIsoDate(d = new Date()) {
        const y = d.getFullYear();
        const m = String(d.getMonth() + 1).padStart(2, '0');
        const day = String(d.getDate()).padStart(2, '0');
        return `${y}-${m}-${day}`;
    }

    function getWeekDates(semana) {
        if (!semana || !semana.fechaInicio) return [];
        const [y, m, d] = semana.fechaInicio.split('T')[0].split('-').map(Number);
        const start = new Date(y, m - 1, d);
        const out = [];
        for (let i = 0; i < 7; i++) {
            const cur = new Date(start);
            cur.setDate(start.getDate() + i);
            out.push({
                fecha: getLocalIsoDate(cur),
                diaCorto: DIAS_CORTO[cur.getDay()],
                diaLargo: DIAS_LARGO[cur.getDay()],
                num: cur.getDate(),
            });
        }
        return out;
    }

    function getGrupoPlan(plan) {
        const raw = (plan?.actividad?.laborMadre || plan?.actividad?.nombre || 'GENERAL').toUpperCase();
        return raw.includes('COSECHA') ? 'COSECHA' : raw;
    }

    function getHorasPlan(plan) {
        if (!plan) return 0;
        const h = plan.horasAjustadas !== null && plan.horasAjustadas !== undefined
            ? plan.horasAjustadas
            : (plan.horasCalculadas || 0);
        return Number(h || 0);
    }

    function toast(msg, type = 'success') {
        const container = document.getElementById('gh-toast-container');
        if (!container) return;
        const colors = {
            success: '#059669',
            error: '#dc2626',
            warning: '#d97706',
            info: '#2563eb',
        };
        const icons = {
            success: 'fa-circle-check',
            error: 'fa-circle-xmark',
            warning: 'fa-triangle-exclamation',
            info: 'fa-circle-info',
        };
        const el = document.createElement('div');
        el.className = 'gh-toast';
        el.style.background = colors[type] || colors.info;
        el.innerHTML = `<i class="fa-solid ${icons[type] || icons.info}"></i><span>${esc(msg)}</span>`;
        container.appendChild(el);
        setTimeout(() => {
            el.style.opacity = '0';
            el.style.transition = 'opacity 0.25s ease';
            setTimeout(() => el.remove(), 260);
        }, 3400);
    }

    async function request(endpoint, method = 'GET', body = null) {
        const opts = {
            method,
            headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin',
        };
        if (body !== null) opts.body = JSON.stringify(body);
        const res = await fetch(`${API_BASE}${endpoint}`, opts);
        if (res.status === 401) {
            toast('Tu sesión ha expirado. Redirigiendo al login...', 'error');
            setTimeout(() => { window.location.href = '/auth/login'; }, 1200);
            throw new Error('Sesión expirada');
        }
        const txt = await res.text();
        let data = {};
        if (txt) {
            try { data = JSON.parse(txt); } catch { data = { raw: txt }; }
        }
        if (!res.ok) {
            const msg = data.error || `Error ${res.status}`;
            toast(msg, 'error');
            throw new Error(msg);
        }
        return data;
    }

    const api = {
        request,
        getDashboard: () => request('/admin/dashboard'),
        getAreas: () => request('/admin/areas'),
        createArea: (d) => request('/admin/areas', 'POST', d),
        updateArea: (id, d) => request(`/admin/areas/${id}`, 'PUT', d),
        deleteArea: (id) => request(`/admin/areas/${id}`, 'DELETE'),
        getProductos: () => request('/admin/productos'),
        createProducto: (d) => request('/admin/productos', 'POST', d),
        updateProducto: (id, d) => request(`/admin/productos/${id}`, 'PUT', d),
        getUnidades: () => request('/admin/unidades'),
        getActividades: () => request('/admin/actividades'),
        createActividad: (d) => request('/admin/actividades', 'POST', d),
        getRendimientos: () => request('/admin/rendimientos'),
        createRendimiento: (d) => request('/admin/rendimientos', 'POST', d),
        updateRendimiento: (id, d) => request(`/admin/rendimientos/${id}`, 'PUT', d),
        deleteRendimiento: (id) => request(`/admin/rendimientos/${id}`, 'DELETE'),
        importarRendimientosCsv: () => request('/admin/importar-rendimientos', 'POST', {}),
        importarRendimientosGrupos: () => request('/admin/importar-rendimientos-grupos', 'POST', {}),

        getSemanas: () => request('/planificacion/semanas'),
        getSemanasDisponibles: () => request('/planificacion/semanas/disponibles'),
        getSemanaActual: () => request('/planificacion/semana-actual'),
        getSemanaSiguiente: () => request('/planificacion/semana-siguiente'),
        cambiarEstadoSemana: (codigo, estado) => request(`/planificacion/semanas/${codigo}/estado`, 'PUT', { estado }),
        copiarPlanificacion: (orig, dest) => request(`/planificacion/semanas/${orig}/copiar-a/${dest}`, 'POST', {}),
        getGrupos: () => request('/planificacion/grupos'),
        getRendimientosGrupo: (g) => request(`/planificacion/grupos/${encodeURIComponent(g)}/rendimientos`),
        getCosechaCultivos: () => request('/planificacion/cosecha/cultivos'),
        getPlanificacionSemana: (cod) => request(`/planificacion/actividades/semana/${cod}`),
        createPlanificacion: (d) => request('/planificacion/actividades', 'POST', d),
        updatePlanificacion: (id, d) => request(`/planificacion/actividades/${id}`, 'PUT', d),
        deletePlanificacion: (id) => request(`/planificacion/actividades/${id}`, 'DELETE'),

        getPlanDiariaSemana: (cod) => request(`/planificacion-diaria/semana/${cod}`),
        savePlanDiaria: (d) => request('/planificacion-diaria', 'POST', d),
        deletePlanDiaria: (id) => request(`/planificacion-diaria/${id}`, 'DELETE'),

        getEjecucionesSemana: (cod) => request(`/ejecucion/semana/${cod}`),
        createEjecucion: (d) => request('/ejecucion', 'POST', d),
        updateEjecucion: (id, d) => request(`/ejecucion/${id}`, 'PUT', d),
        deleteEjecucion: (id) => request(`/ejecucion/${id}`, 'DELETE'),
        recalcularTodo: () => request('/ejecucion/recalcular-todo', 'POST', {}),
        getCosechasErp: (sem) => request(`/ejecucion/cosechas-erp?semana=${encodeURIComponent(sem)}`),

        getComparativaSemana: (cod) => request(`/comparativa/semana/${cod}`),
        getComparativaDia: (fecha) => request(`/comparativa/dia/${fecha}`),
        getAlertaHoras: (cod) => request(`/comparativa/alerta/${cod}`),

        getTrabajadores: () => request('/personal/trabajadores'),
        createTrabajador: (d) => request('/personal/trabajadores', 'POST', d),
        toggleTrabajador: (id) => request(`/personal/trabajadores/${id}/toggle-activo`, 'PUT'),
        importarPersonalCsv: () => request('/personal/importar-csv', 'POST', {}),
    };

    const TITLES = {
        dashboard: ['Dashboard de Gestión de Horas', 'Indicadores de avance semanal, nómina ideal e historial por labor'],
        planificacion: ['Planificación — Semana Actual', 'Asignación semanal de horas y metas por labor, cultivo y bloque'],
        'planificacion-siguiente': ['Planificación — Semana Siguiente', 'Preparación, copia y autorización de la próxima semana laboral'],
        'planificacion-diaria': ['Planificación Diaria', 'Distribución de las horas semanales por cada día de la semana'],
        ejecucion: ['Ejecución Diaria', 'Registro de horas reales, sincronización directa con Cosechas ERP e imprevistos'],
        comparativa: ['Comparativa Plan vs Real', 'Control de desviaciones semanales y diarias con alertas de consumo'],
        personal: ['Gestión de Personal y Áreas', 'Nómina operativa activa, áreas de trabajo e importación CSV'],
        rendimientos: ['Catálogo de Rendimientos', 'Estándares de rendimiento por grupo/cultivo/labor y propagación automática'],
    };

    function populateModulosDatalist() {
        const dl = document.getElementById('gh-list-bloques');
        if (!dl) return;
        const mods = (window.GH_CONFIG && window.GH_CONFIG.modulos) || [];
        dl.innerHTML = mods.map((m) => `<option value="${esc(m)}"></option>`).join('');
    }

    async function updateHeaderStatus() {
        try {
            const sem = await api.getSemanaActual();
            const badge = document.getElementById('gh-semana-badge');
            if (badge && sem) {
                badge.innerHTML = `<i class="fa-solid fa-calendar-week me-1"></i> Semana Activa: <strong class="tabular-nums">${esc(sem.codigoAass)}</strong>`;
            }
            if (sem && sem.codigoAass) {
                const alerta = await api.getAlertaHoras(sem.codigoAass).catch(() => null);
                const banner = document.getElementById('gh-alerta-banner');
                const texto = document.getElementById('gh-alerta-texto');
                if (banner && texto && alerta && alerta.alertaActiva) {
                    banner.classList.remove('d-none', 'alert-warning', 'alert-danger');
                    banner.classList.add('d-flex', alerta.nivel === 'danger' ? 'alert-danger' : 'alert-warning');
                    texto.textContent = alerta.mensaje;
                } else if (banner) {
                    banner.classList.add('d-none');
                    banner.classList.remove('d-flex');
                }
            }
        } catch {
            // noop
        }
    }

    function registerView(name, fn) {
        views[name] = fn;
    }

    async function renderView(name) {
        currentView = name;
        const [title, sub] = TITLES[name] || ['Gestión de Horas', ''];
        const titleEl = document.getElementById('gh-view-title');
        const subEl = document.getElementById('gh-view-subtitle');
        if (titleEl) titleEl.textContent = title;
        if (subEl) subEl.textContent = sub;

        document.querySelectorAll('#gh-subnav .nav-pill-btn').forEach((el) => {
            el.classList.toggle('active', el.dataset.view === name);
        });

        const root = document.getElementById('gh-view-root');
        if (!root) return;
        root.innerHTML = `
            <div class="gh-card p-5 text-center text-muted">
                <div class="spinner-border text-success mb-2" role="status"></div>
                <div class="small fw-semibold">Cargando ${esc(title)}...</div>
            </div>
        `;
        try {
            if (typeof views[name] === 'function') {
                await views[name](root);
            } else {
                root.innerHTML = `<div class="alert alert-warning">Vista "${esc(name)}" no registrada.</div>`;
            }
        } catch (err) {
            console.error(err);
            root.innerHTML = `<div class="alert alert-danger"><i class="fa-solid fa-circle-exclamation me-2"></i>Error cargando vista: ${esc(err.message)}</div>`;
        }
    }

    async function refresh() {
        const btn = document.getElementById('gh-btn-sync');
        if (btn) btn.disabled = true;
        await updateHeaderStatus();
        await renderView(currentView);
        if (btn) btn.disabled = false;
        toast('Datos actualizados desde PostgreSQL', 'success');
    }

    /**
     * Evaluador matemático seguro estilo Excel (sin eval/Function):
     * Soporta +200+400, =200+400, 200+400, 20*25, (100+200)/2 y coma decimal.
     */
    function evalExcelExpr(raw) {
        if (raw === null || raw === undefined) return NaN;
        if (typeof raw === 'number') return Number.isFinite(raw) ? raw : NaN;
        let s = String(raw).trim();
        if (!s) return NaN;
        // Quitar '=' inicial y normalizar comas decimales y 'x'/'X' como multiplicación
        s = s.replace(/^=+/, '').replace(/,/g, '.').replace(/[xX×]/g, '*').replace(/\s+/g, '');
        // Durante la escritura en vivo, ignorar operadores colgantes al final (ej. "200+" -> "200")
        s = s.replace(/[+\-*/]+$/, '');
        if (!s) return NaN;
        // Validar estrictamente caracteres matemáticos permitidos
        if (!/^[0-9.+\-*/()]+$/.test(s)) return NaN;

        let pos = 0;
        function parseExpr() {
            let val = parseTerm();
            while (pos < s.length && (s[pos] === '+' || s[pos] === '-')) {
                const op = s[pos++];
                const rhs = parseTerm();
                val = op === '+' ? val + rhs : val - rhs;
            }
            return val;
        }
        function parseTerm() {
            let val = parseFactor();
            while (pos < s.length && (s[pos] === '*' || s[pos] === '/')) {
                const op = s[pos++];
                const rhs = parseFactor();
                val = op === '*' ? val * rhs : (rhs !== 0 ? val / rhs : NaN);
            }
            return val;
        }
        function parseFactor() {
            if (s[pos] === '+') { pos++; return parseFactor(); }
            if (s[pos] === '-') { pos++; return -parseFactor(); }
            if (s[pos] === '(') {
                pos++;
                const v = parseExpr();
                if (s[pos] === ')') pos++;
                return v;
            }
            const start = pos;
            while (pos < s.length && ((s[pos] >= '0' && s[pos] <= '9') || s[pos] === '.')) pos++;
            if (pos === start) return NaN;
            return parseFloat(s.slice(start, pos));
        }

        const res = parseExpr();
        if (pos !== s.length || !Number.isFinite(res)) return NaN;
        return res;
    }

    function moveVerticalCell(inp, dir) {
        const td = inp.closest('td');
        const tr = inp.closest('tr');
        if (!td || !tr) return false;
        const colIdx = td.cellIndex;
        let nextTr = dir > 0 ? tr.nextElementSibling : tr.previousElementSibling;
        while (nextTr) {
            const cell = nextTr.cells && nextTr.cells[colIdx];
            const target = cell ? cell.querySelector('input:not([type="checkbox"]):not([type="hidden"]):not([disabled])') : null;
            if (target) {
                target.focus();
                if (typeof target.select === 'function') target.select();
                return true;
            }
            nextTr = dir > 0 ? nextTr.nextElementSibling : nextTr.previousElementSibling;
        }
        return false;
    }

    function bindExcelInput(inp, decimals = 2) {
        if (!inp) return;
        const resolveAndFormat = () => {
            const raw = (inp.value || '').trim();
            if (!raw) return;
            // Solo formatear si contenía fórmula/operador (ej. +200+400 o =200+400)
            if (/[=+\-*/xX×()]/.test(raw)) {
                const val = evalExcelExpr(raw);
                if (Number.isFinite(val)) {
                    const rounded = Number(val.toFixed(decimals));
                    inp.value = String(rounded);
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                }
            }
        };
        inp.addEventListener('blur', resolveAndFormat);
        inp.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                resolveAndFormat();
                const dir = (e.key === 'ArrowUp' || (e.key === 'Enter' && e.shiftKey)) ? -1 : 1;
                moveVerticalCell(inp, dir);
            }
        });
    }

    async function init(initialView) {
        populateModulosDatalist();
        await updateHeaderStatus();
        await renderView(initialView || 'dashboard');
    }

    return {
        api,
        esc,
        fmtNum,
        toast,
        getLocalIsoDate,
        getWeekDates,
        getGrupoPlan,
        getHorasPlan,
        evalExcelExpr,
        bindExcelInput,
        TALLOS_POR_MALLA,
        DENSIDADES,
        registerView,
        renderView,
        refresh,
        init,
        updateHeaderStatus,
    };
})();
