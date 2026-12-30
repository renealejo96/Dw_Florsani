/* Vista Ejecución Diaria — Gestión de Horas (con Sync nativo Cosechas ERP) */
GH.registerView('ejecucion', async (root) => {
    const semActual = await GH.api.getSemanaActual().catch(() => null);
    if (!semActual) {
        root.innerHTML = '<div class="alert alert-warning">No hay semana activa en ejecución.</div>';
        return;
    }

    const hoyIso = GH.getLocalIsoDate();
    const weekDates = GH.getWeekDates(semActual);
    let fechaSel = window._ghFechaGlobal || (weekDates.some((d) => d.fecha === hoyIso) ? hoyIso : weekDates[0]?.fecha || hoyIso);
    let grupoActivo = window._ghEjGrupo || '';
    let cultivoActivo = window._ghEjCultivo || '';
    let editingEjIds = new Set();
    const gruposCatalogo = await GH.api.getGrupos().catch(() => []);

    async function render() {
        const [planItems, ejecuciones, planDiaria, cosechasErp] = await Promise.all([
            GH.api.getPlanificacionSemana(semActual.codigoAass).catch(() => []),
            GH.api.getEjecucionesSemana(semActual.codigoAass).catch(() => []),
            GH.api.getPlanDiariaSemana(semActual.codigoAass).catch(() => []),
            GH.api.getCosechasErp(semActual.codigoAass).catch(() => ({ datos: [], totales_por_fecha_producto: {}, totales_semana_producto: {} })),
        ]);

        // Mapa de horas y unidades planificadas hoy en Plan Diario por planificacionId
        const planDiaPorId = {};
        const planDiaUnidPorId = {};
        (planDiaria || []).forEach((pd) => {
            if (pd.fecha === fechaSel) {
                const pid = pd.planificacionId || pd.planificacion?.id;
                if (pid) {
                    planDiaPorId[pid] = (planDiaPorId[pid] || 0) + Number(pd.horasAsignadas || 0);
                    if (pd.unidadesAsignadas != null) {
                        planDiaUnidPorId[pid] = (planDiaUnidPorId[pid] || 0) + Number(pd.unidadesAsignadas || 0);
                    }
                }
            }
        });

        // Totales reales inyectados automáticamente desde Módulo de Cosechas ERP (día y semana)
        const erpDiaPorProd = (cosechasErp && cosechasErp.totales_por_fecha_producto && cosechasErp.totales_por_fecha_producto[fechaSel]) || {};
        const erpSemPorProd = (cosechasErp && cosechasErp.totales_semana_producto) || {};

        // Unidades ya registradas hoy en ejecuciones por planificacionId (para no duplicar ni dejar abierta una actividad ya registrada)
        const ejecUnidHoyPorPlan = {};
        const ejecHoyIds = new Set();
        ejecuciones.filter((e) => e.fecha === fechaSel).forEach((e) => {
            const pid = e.planificacionId || e.planificacion?.id;
            if (pid) {
                ejecHoyIds.add(pid);
                ejecUnidHoyPorPlan[pid] = (ejecUnidHoyPorPlan[pid] || 0) + Number(e.unidadesReales || 0);
            }
        });

        const grupos = Array.from(new Set(planItems.map((p) => GH.getGrupoPlan(p)))).sort();
        if (grupos.length && !grupos.includes(grupoActivo)) {
            grupoActivo = grupos.includes('COSECHA') ? 'COSECHA' : grupos[0];
        }

        const isCosecha = grupoActivo === 'COSECHA';
        const itemsGrupo = planItems.filter((p) => GH.getGrupoPlan(p) === grupoActivo);
        const cultivosMap = new Map();
        itemsGrupo.forEach((p) => {
            const c = p.actividad?.producto;
            cultivosMap.set(c?.codigo || 'GENERAL', c?.nombre || 'General');
        });
        const cultivos = Array.from(cultivosMap.entries()).map(([codigo, nombre]) => ({ codigo, nombre }));
        if (!isCosecha && cultivos.length && !cultivos.some((c) => c.codigo === cultivoActivo)) {
            cultivoActivo = cultivos[0].codigo;
        }

        const itemsFiltrados = isCosecha
            ? itemsGrupo
            : itemsGrupo.filter((p) => (p.actividad?.producto?.codigo || 'GENERAL') === cultivoActivo);

        // Excluir actividades que ya fueron registradas hoy (salvo en COSECHA si llegaron tallos nuevos desde el ERP)
        const itemsPendientes = itemsFiltrados.filter((p) => {
            if (!ejecHoyIds.has(p.id)) return true;
            if (isCosecha) {
                const pc = (p.actividad?.producto?.codigo || '').toUpperCase();
                const tErp = Number(erpDiaPorProd[pc]?.tallos || 0);
                const tReg = Number(ejecUnidHoyPorPlan[p.id] || 0);
                return tErp > tReg;
            }
            return false;
        });

        const ejecDia = ejecuciones.filter((e) => e.fecha === fechaSel);
        const totalHorasDia = ejecDia.reduce((s, e) => s + Number(e.horasReales || 0), 0);

        root.innerHTML = `
            <!-- Selector de día -->
            <div class="gh-card p-3 mb-3">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2">
                    <div class="fw-bold small text-uppercase text-muted">
                        Ejecución Semana ${GH.esc(semActual.codigoAass)} &bull; Total ${GH.esc(fechaSel)}:
                        <span class="text-success tabular-nums">${GH.fmtNum(totalHorasDia, 2)} h</span>
                    </div>
                    <button type="button" class="btn btn-outline-warning btn-sm fw-semibold" id="gh-btn-open-imprevisto">
                        <i class="fa-solid fa-bolt me-1"></i>+ Actividad Imprevista
                    </button>
                </div>
                <div class="gh-day-strip">
                    ${weekDates.map((d) => {
                        const hDia = ejecuciones.filter((x) => x.fecha === d.fecha).reduce((s, x) => s + Number(x.horasReales || 0), 0);
                        return `
                            <button type="button" class="gh-day-btn ${d.fecha === fechaSel ? 'active' : ''} ${d.fecha === hoyIso ? 'is-today' : ''}" data-ej-fecha="${d.fecha}">
                                <div class="small fw-bold text-uppercase" style="font-size:0.7rem;">${d.diaCorto}</div>
                                <div class="fs-5 fw-bold lh-1 my-1">${d.num}</div>
                                <div class="tabular-nums" style="font-size:0.7rem;">${GH.fmtNum(hDia, 1)}h</div>
                            </button>
                        `;
                    }).join('')}
                </div>
            </div>

            <!-- Panel de registro de ejecución -->
            <div class="gh-card p-3 mb-3">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2">
                    <div class="d-flex flex-wrap gap-2">
                        ${grupos.length ? grupos.map((g) => `
                            <button type="button" class="gh-chip-btn ${g === grupoActivo ? 'active' : ''}" data-ej-grupo="${GH.esc(g)}">${GH.esc(g)}</button>
                        `).join('') : '<span class="small text-muted">Sin planificación en la semana activa.</span>'}
                    </div>
                    ${isCosecha ? `
                        <button type="button" class="btn btn-outline-primary btn-sm fw-semibold" id="gh-btn-sync-cosecha" title="Volver a consultar los tallos registrados hoy en el módulo Cosechas">
                            <i class="fa-solid fa-arrows-rotate me-1"></i>Actualizar desde Cosechas ERP
                        </button>
                    ` : ''}
                </div>

                ${!isCosecha && cultivos.length ? `
                    <div class="d-flex flex-wrap gap-2 mb-3">
                        ${cultivos.map((c) => `
                            <button type="button" class="gh-chip-btn cultivo ${c.codigo === cultivoActivo ? 'active' : ''}" data-ej-cultivo="${GH.esc(c.codigo)}">${GH.esc(c.nombre)}</button>
                        `).join('')}
                    </div>
                ` : ''}

                ${itemsPendientes.length ? `
                    <div class="table-responsive">
                        <table class="table table-sm table-hover gh-table mb-0">
                            <thead>
                                <tr>
                                    <th>Cultivo / Actividad</th>
                                    ${!isCosecha ? '<th>Bloque</th>' : ''}
                                    <th class="text-end">Plan Hoy</th>
                                    <th class="text-end">Avance Semanal</th>
                                    <th style="width:185px;">${isCosecha ? 'Tallos Reales (ERP Auto)' : 'Unidades Reales'}</th>
                                    <th style="width:125px;">Horas Reales</th>
                                    <th class="text-end">Rend. Real</th>
                                    <th class="text-end">Guardar</th>
                                </tr>
                            </thead>
                            <tbody id="gh-ej-tbody">
                                ${itemsPendientes.map((p) => {
                                    const hPlan = GH.getHorasPlan(p);
                                    const hEjec = Number(p.horasEjecutadas || 0);
                                    const pct = hPlan > 0 ? Math.min((hEjec / hPlan) * 100, 100) : 0;
                                    const prodCod = (p.actividad?.producto?.codigo || '').toUpperCase();
                                    const hPlanHoy = Number(planDiaPorId[p.id] || 0);
                                    const uPlanHoy = Number(planDiaUnidPorId[p.id] || 0);
                                    const erpHoy = isCosecha ? (erpDiaPorProd[prodCod] || null) : null;
                                    const erpSem = isCosecha ? (erpSemPorProd[prodCod] || null) : null;
                                    const tallosErpHoy = erpHoy ? Number(erpHoy.tallos || 0) : 0;
                                    const mallasErpHoy = erpHoy ? Number(erpHoy.mallas || 0) : 0;
                                    const yaRegHoy = Number(ejecUnidHoyPorPlan[p.id] || 0);
                                    // Auto-inyectar tallos reales del ERP y bloquear su edición cuando proviene del ERP
                                    const tallosSugeridos = isCosecha ? Math.max(0, tallosErpHoy - yaRegHoy) : '';
                                    const erpLocked = isCosecha && tallosSugeridos > 0;
                                    const valInicialUnid = erpLocked ? tallosSugeridos : '';
                                    const metaSemTallos = isCosecha ? Number(p.unidadesPlanificadas || 0) : 0;
                                    const tpmProd = Number(p.actividad?.producto?.tallosPorMalla || 25);
                                    return `
                                        <tr data-plan-id="${p.id}" data-prod-cod="${GH.esc(prodCod)}" data-is-cosecha="${isCosecha}" data-tpm="${tpmProd}">
                                            <td>
                                                <div class="fw-bold">${GH.esc(p.actividad?.producto?.nombre || 'General')}</div>
                                                <div class="small text-muted">${GH.esc(p.actividad?.nombre || '')}</div>
                                                ${isCosecha && metaSemTallos > 0 ? `
                                                    <div class="text-muted tabular-nums" style="font-size:0.70rem;">
                                                        Plan sem: <strong>${GH.fmtNum(metaSemTallos, 0)}</strong> tallos
                                                        ${erpSem ? ` &bull; ERP sem: <strong class="text-success">${GH.fmtNum(erpSem.tallos, 0)}</strong>` : ''}
                                                    </div>
                                                ` : ''}
                                            </td>
                                            ${!isCosecha ? `<td><span class="badge bg-light text-dark border font-monospace">${GH.esc(p.bloque || p.valvulas || 'General')}</span></td>` : ''}
                                            <td class="text-end tabular-nums">
                                                ${hPlanHoy > 0
                                                    ? `<span class="badge bg-primary-subtle text-primary border border-primary-subtle fw-bold">${GH.fmtNum(hPlanHoy, 2)} h</span>
                                                       ${uPlanHoy > 0 ? `<div class="text-muted" style="font-size:0.68rem;">${GH.fmtNum(uPlanHoy, isCosecha ? 0 : 1)} ${isCosecha ? 'tallos' : 'u'}</div>` : ''}`
                                                    : `<span class="text-muted small">0.0 h</span>`}
                                            </td>
                                            <td class="text-end" style="min-width:130px;">
                                                <div class="small tabular-nums fw-semibold">${GH.fmtNum(hEjec, 1)} / ${GH.fmtNum(hPlan, 1)} h</div>
                                                <div class="gh-progress mt-1">
                                                    <div class="gh-progress-bar ${pct >= 90 ? 'bg-danger' : pct >= 70 ? 'bg-warning' : 'bg-success'}" style="width:${pct}%"></div>
                                                </div>
                                            </td>
                                            <td>
                                                <div class="input-group input-group-sm">
                                                    ${erpLocked ? `<span class="input-group-text bg-success-subtle border-success text-success" title="Dato oficial inyectado desde Cosechas ERP (solo lectura)"><i class="fa-solid fa-lock"></i></span>` : ''}
                                                    <input type="text" inputmode="decimal" autocomplete="off"
                                                           class="form-control form-control-sm text-end tabular-nums gh-ej-unid ${erpLocked ? 'border-success bg-success-subtle text-success fw-bold' : ''}"
                                                           value="${valInicialUnid}"
                                                           ${erpLocked ? 'readonly tabindex="-1"' : 'placeholder="0 o +200+400"'}
                                                           title="${erpLocked ? 'Bloqueado: tallos inyectados automáticamente desde Cosechas ERP' : 'Acepta fórmulas estilo Excel (ej: +200+400)'}">
                                                </div>
                                                ${isCosecha ? (
                                                    tallosErpHoy > 0
                                                        ? `<div class="text-success fw-semibold tabular-nums mt-1" style="font-size:0.68rem;">
                                                             <i class="fa-solid fa-scissors me-1"></i>ERP hoy: ${GH.fmtNum(tallosErpHoy, 0)} (${mallasErpHoy}m)${yaRegHoy > 0 ? ` · Ya reg: ${GH.fmtNum(yaRegHoy, 0)}` : ''}
                                                           </div>`
                                                        : `<div class="text-muted mt-1" style="font-size:0.68rem;">Sin cosecha ERP hoy</div>`
                                                ) : ''}
                                            </td>
                                            <td>
                                                <input type="text" inputmode="decimal" autocomplete="off" class="form-control form-control-sm text-end tabular-nums gh-ej-horas" placeholder="0.0 o +4+3.5" title="Acepta fórmulas estilo Excel (ej: +4+3.5)">
                                            </td>
                                            <td class="text-end tabular-nums fw-bold text-primary gh-ej-rend">--</td>
                                            <td class="text-end">
                                                <button type="button" class="btn btn-success btn-sm gh-ej-save">
                                                    <i class="fa-solid fa-check"></i>
                                                </button>
                                            </td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                            ${isCosecha ? (() => {
                                const sumPlanHoy = itemsPendientes.reduce((s, p) => s + Number(planDiaPorId[p.id] || 0), 0);
                                const sumMetaSem = itemsPendientes.reduce((s, p) => s + Number(p.unidadesPlanificadas || 0), 0);
                                const sumErpHoy = itemsPendientes.reduce((s, p) => {
                                    const pc = (p.actividad?.producto?.codigo || '').toUpperCase();
                                    return s + Number(erpDiaPorProd[pc]?.tallos || 0);
                                }, 0);
                                return `
                                <tfoot>
                                    <tr class="table-light fw-bold small">
                                        <td>PENDIENTES COSECHA (Plan sem: ${GH.fmtNum(sumMetaSem, 0)} tallos)</td>
                                        <td class="text-end tabular-nums text-primary">${GH.fmtNum(sumPlanHoy, 2)} h</td>
                                        <td></td>
                                        <td class="text-end tabular-nums text-success">ERP hoy: ${GH.fmtNum(sumErpHoy, 0)} tallos</td>
                                        <td colspan="3"></td>
                                    </tr>
                                </tfoot>`;
                            })() : ''}
                        </table>
                    </div>
                ` : (itemsFiltrados.length
                    ? `<div class="small text-success fw-semibold text-center py-3"><i class="fa-solid fa-circle-check me-1"></i>Todas las actividades de este grupo ya fueron registradas para ${GH.esc(fechaSel)}. Puedes revisarlas o editarlas en el Historial abajo.</div>`
                    : '<div class="small text-muted text-center py-3">Sin actividades planificadas para este filtro.</div>')}
            </div>

            <!-- Historial de ejecuciones del día -->
            <div class="gh-card p-3">
                <h6 class="fw-bold mb-3"><i class="fa-solid fa-clock-rotate-left text-success me-2"></i>Historial Registrado (${GH.esc(fechaSel)})</h6>
                ${ejecDia.length ? `
                    <div class="table-responsive">
                        <table class="table table-sm table-hover gh-table mb-0">
                            <thead>
                                <tr>
                                    <th>Grupo</th>
                                    <th>Cultivo / Labor</th>
                                    <th>Bloque</th>
                                    <th class="text-end" style="width:140px;">Unidades</th>
                                    <th class="text-end" style="width:120px;">Horas</th>
                                    <th class="text-end">Rend. Real</th>
                                    <th>Obs.</th>
                                    <th class="text-end" style="width:110px;">Acciones</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${ejecDia.map((e) => {
                                    const act = e.actividad || e.planificacion?.actividad;
                                    const isEditing = editingEjIds.has(e.id);
                                    const grpE = (act?.laborMadre || 'GENERAL').toUpperCase();
                                    const esCosE = grpE === 'COSECHA';
                                    const prodCodE = (act?.producto?.codigo || '').toUpperCase();
                                    const erpLockedHist = esCosE && Number(erpDiaPorProd[prodCodE]?.tallos || 0) > 0;
                                    const bloqueTxt = esCosE ? '-' : (e.planificacion?.bloque || e.planificacion?.valvulas || '-');
                                    return `
                                        <tr data-ej-id="${e.id}" class="${isEditing ? 'table-warning' : ''}">
                                            <td><span class="badge bg-secondary-subtle text-dark">${GH.esc(grpE)}</span></td>
                                            <td><strong>${GH.esc(act?.producto?.nombre || 'General')}</strong> — ${GH.esc(act?.nombre || '')}</td>
                                            <td>${GH.esc(bloqueTxt)}</td>
                                            <td class="text-end">
                                                ${isEditing ? `
                                                    <div class="input-group input-group-sm justify-content-end">
                                                        ${erpLockedHist ? `<span class="input-group-text bg-success-subtle border-success text-success" title="Bloqueado: dato oficial Cosechas ERP"><i class="fa-solid fa-lock"></i></span>` : ''}
                                                        <input type="text" inputmode="decimal" autocomplete="off"
                                                               class="form-control form-control-sm text-end tabular-nums gh-hist-unid ${erpLockedHist ? 'bg-success-subtle border-success text-success fw-bold' : ''}"
                                                               style="max-width:110px;"
                                                               value="${e.unidadesReales ?? 0}"
                                                               ${erpLockedHist ? 'readonly tabindex="-1"' : ''}
                                                               title="${erpLockedHist ? 'Bloqueado: dato inyectado desde Cosechas ERP' : 'Acepta fórmulas estilo Excel'}">
                                                    </div>
                                                ` : `
                                                    <span class="fw-semibold tabular-nums">
                                                        ${erpLockedHist ? '<i class="fa-solid fa-lock text-success me-1" style="font-size:0.7rem;" title="Dato Cosechas ERP"></i>' : ''}
                                                        ${GH.fmtNum(e.unidadesReales ?? 0, esCosE ? 0 : 1)}
                                                    </span>
                                                `}
                                            </td>
                                            <td class="text-end">
                                                ${isEditing
                                                    ? `<input type="text" inputmode="decimal" autocomplete="off" class="form-control form-control-sm text-end tabular-nums gh-hist-horas ms-auto" style="max-width:95px;" value="${e.horasReales ?? 0}" title="Acepta fórmulas estilo Excel">`
                                                    : `<span class="fw-bold text-success tabular-nums">${GH.fmtNum(e.horasReales ?? 0, 2)} h</span>`}
                                            </td>
                                            <td class="text-end tabular-nums fw-bold text-primary">${GH.fmtNum(e.rendimientoReal, 2)}</td>
                                            <td class="small text-muted">${GH.esc(e.observacion || '')}</td>
                                            <td class="text-end text-nowrap">
                                                ${isEditing ? `
                                                    <button class="btn btn-success btn-sm gh-hist-upd" title="Guardar cambios"><i class="fa-solid fa-check"></i></button>
                                                    <button class="btn btn-outline-secondary btn-sm gh-hist-cancel" title="Cancelar edición"><i class="fa-solid fa-xmark"></i></button>
                                                ` : `
                                                    <button class="btn btn-outline-primary btn-sm gh-hist-edit" title="Editar ejecución"><i class="fa-solid fa-pen-to-square"></i></button>
                                                    <button class="btn btn-outline-danger btn-sm gh-hist-del" title="Eliminar"><i class="fa-solid fa-trash"></i></button>
                                                `}
                                            </td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                            <tfoot>
                                <tr class="table-light fw-bold small">
                                    <td colspan="4" class="text-uppercase">TOTAL REGISTRADO (${GH.esc(fechaSel)})</td>
                                    <td class="text-end tabular-nums text-success">${GH.fmtNum(totalHorasDia, 2)} h</td>
                                    <td colspan="3"></td>
                                </tr>
                            </tfoot>
                        </table>
                    </div>
                ` : '<div class="small text-muted text-center py-3">Sin ejecuciones registradas para esta fecha.</div>'}
            </div>

            <!-- Modal Actividad Imprevista -->
            <div class="modal fade" id="ghImprevistoModal" tabindex="-1">
                <div class="modal-dialog">
                    <div class="modal-content">
                        <div class="modal-header bg-warning-subtle">
                            <h6 class="modal-title fw-bold"><i class="fa-solid fa-bolt text-warning me-2"></i>Registrar Actividad Imprevista</h6>
                            <button type="button" class="btn-close" data-bs-dismiss="modal"></button>
                        </div>
                        <div class="modal-body">
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Grupo / Labor Madre</label>
                                <select class="form-select form-select-sm" id="gh-imp-grupo">
                                    <option value="">Seleccionar...</option>
                                    ${gruposCatalogo.map((g) => `<option value="${GH.esc(g)}">${GH.esc(g)}</option>`).join('')}
                                </select>
                            </div>
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Cultivo / Labor</label>
                                <select class="form-select form-select-sm" id="gh-imp-rend">
                                    <option value="">Selecciona un grupo primero</option>
                                </select>
                            </div>
                            <div class="row g-2 mb-2">
                                <div class="col-6">
                                    <label class="form-label small fw-bold">Bloque</label>
                                    <input type="text" list="gh-list-bloques" class="form-control form-control-sm" id="gh-imp-bloque" placeholder="Ej: 11">
                                </div>
                                <div class="col-6">
                                    <label class="form-label small fw-bold">Unidades Reales</label>
                                    <input type="text" inputmode="decimal" autocomplete="off" class="form-control form-control-sm" id="gh-imp-unid" placeholder="Ej: 100 o +60+40">
                                </div>
                            </div>
                            <div class="row g-2">
                                <div class="col-6">
                                    <label class="form-label small fw-bold">Horas Reales</label>
                                    <input type="text" inputmode="decimal" autocomplete="off" class="form-control form-control-sm" id="gh-imp-horas" placeholder="Ej: 4 o +2+2.5">
                                </div>
                                <div class="col-6">
                                    <label class="form-label small fw-bold">Observación</label>
                                    <input type="text" class="form-control form-control-sm" id="gh-imp-obs" value="[EJECUCION IMPREVISTA]">
                                </div>
                            </div>
                        </div>
                        <div class="modal-footer">
                            <button type="button" class="btn btn-secondary btn-sm" data-bs-dismiss="modal">Cancelar</button>
                            <button type="button" class="btn btn-warning btn-sm fw-bold" id="gh-imp-save">Guardar Imprevisto</button>
                        </div>
                    </div>
                </div>
            </div>
        `;

        // Eventos selector de día, grupo y cultivo
        root.querySelectorAll('[data-ej-fecha]').forEach((b) => {
            b.addEventListener('click', () => { fechaSel = b.dataset.ejFecha; window._ghFechaGlobal = fechaSel; editingEjIds.clear(); render(); });
        });
        root.querySelectorAll('[data-ej-grupo]').forEach((b) => {
            b.addEventListener('click', () => { grupoActivo = b.dataset.ejGrupo; window._ghEjGrupo = grupoActivo; cultivoActivo = ''; render(); });
        });
        root.querySelectorAll('[data-ej-cultivo]').forEach((b) => {
            b.addEventListener('click', () => { cultivoActivo = b.dataset.ejCultivo; window._ghEjCultivo = cultivoActivo; render(); });
        });

        // Cálculo en vivo de rendimiento real y guardado
        root.querySelectorAll('#gh-ej-tbody tr').forEach((tr) => {
            const inU = tr.querySelector('.gh-ej-unid');
            const inH = tr.querySelector('.gh-ej-horas');
            const rCell = tr.querySelector('.gh-ej-rend');
            const esCosRow = tr.dataset.isCosecha === 'true';
            const tpmRow = parseFloat(tr.dataset.tpm) || 25;
            if (inU && !inU.readOnly) GH.bindExcelInput(inU, esCosRow ? 0 : 2);
            GH.bindExcelInput(inH, 2);
            const updateRend = () => {
                const u = GH.evalExcelExpr(inU.value);
                const h = GH.evalExcelExpr(inH.value);
                if (Number.isFinite(u) && u > 0 && Number.isFinite(h) && h > 0) {
                    const uPorH = u / h;
                    if (esCosRow) {
                        const mPorH = uPorH / tpmRow;
                        rCell.innerHTML = `<div>${GH.fmtNum(uPorH, 0)} t/h</div><div class="text-muted fw-normal" style="font-size:0.68rem;">(${GH.fmtNum(mPorH, 2)} m/h)</div>`;
                    } else {
                        rCell.textContent = GH.fmtNum(uPorH, 2);
                    }
                } else {
                    rCell.textContent = '--';
                }
            };
            inU?.addEventListener('input', updateRend);
            inH?.addEventListener('input', updateRend);
            tr.querySelector('.gh-ej-save')?.addEventListener('click', async () => {
                const u = GH.evalExcelExpr(inU.value);
                const h = GH.evalExcelExpr(inH.value);
                if (!Number.isFinite(u) || !Number.isFinite(h) || u <= 0 || h <= 0) return GH.toast('Ingresa unidades y horas reales > 0', 'warning');
                await GH.api.createEjecucion({
                    planificacionId: Number(tr.dataset.planId),
                    fecha: fechaSel,
                    horasReales: Number(h.toFixed(2)),
                    unidadesReales: esCosRow ? Math.round(u) : Number(u.toFixed(2)),
                });
                GH.toast('Ejecución registrada', 'success');
                GH.updateHeaderStatus();
                render();
            });
        });

        // Botón refrescar manualmente Cosechas ERP en vivo
        document.getElementById('gh-btn-sync-cosecha')?.addEventListener('click', async () => {
            GH.toast('Actualizando tallos reales desde Cosechas ERP...', 'info');
            await render();
        });

        // Historial editar / cancelar / actualizar / eliminar (protegido contra cambios accidentales)
        root.querySelectorAll('.gh-hist-unid').forEach((inp) => {
            if (!inp.readOnly) GH.bindExcelInput(inp, 2);
        });
        root.querySelectorAll('.gh-hist-horas').forEach((inp) => GH.bindExcelInput(inp, 2));
        root.querySelectorAll('.gh-hist-edit').forEach((btn) => {
            btn.addEventListener('click', () => {
                editingEjIds.add(Number(btn.closest('tr').dataset.ejId));
                render();
            });
        });
        root.querySelectorAll('.gh-hist-cancel').forEach((btn) => {
            btn.addEventListener('click', () => {
                editingEjIds.delete(Number(btn.closest('tr').dataset.ejId));
                render();
            });
        });
        root.querySelectorAll('.gh-hist-upd').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const tr = btn.closest('tr');
                const ejId = Number(tr.dataset.ejId);
                const u = GH.evalExcelExpr(tr.querySelector('.gh-hist-unid').value);
                const h = GH.evalExcelExpr(tr.querySelector('.gh-hist-horas').value);
                if (!Number.isFinite(u) || !Number.isFinite(h) || u < 0 || h <= 0) {
                    return GH.toast('Ingresa unidades y horas válidas', 'warning');
                }
                await GH.api.updateEjecucion(ejId, {
                    unidadesReales: Number(u.toFixed(2)),
                    horasReales: Number(h.toFixed(2)),
                });
                editingEjIds.delete(ejId);
                GH.toast('Ejecución actualizada', 'success');
                GH.updateHeaderStatus();
                render();
            });
        });
        root.querySelectorAll('.gh-hist-del').forEach((btn) => {
            btn.addEventListener('click', async () => {
                if (!confirm('¿Eliminar esta ejecución?')) return;
                await GH.api.deleteEjecucion(Number(btn.closest('tr').dataset.ejId));
                GH.toast('Ejecución eliminada', 'success');
                GH.updateHeaderStatus();
                render();
            });
        });

        // Modal Imprevisto
        const modalEl = document.getElementById('ghImprevistoModal');
        const impModal = modalEl ? new bootstrap.Modal(modalEl) : null;
        document.getElementById('gh-btn-open-imprevisto')?.addEventListener('click', () => impModal?.show());
        let impRends = [];
        document.getElementById('gh-imp-grupo')?.addEventListener('change', async (e) => {
            const g = e.target.value;
            const sel = document.getElementById('gh-imp-rend');
            if (!g) { sel.innerHTML = '<option value="">Selecciona un grupo</option>'; return; }
            impRends = await GH.api.getRendimientosGrupo(g).catch(() => []);
            sel.innerHTML = impRends.map((r) => `<option value="${r.id}">${GH.esc(r.producto)} — ${GH.esc(r.labor)} (${GH.fmtNum(r.rendimiento, 2)} ${GH.esc(r.unidadAbrev)})</option>`).join('');
        });
        GH.bindExcelInput(document.getElementById('gh-imp-unid'), 2);
        GH.bindExcelInput(document.getElementById('gh-imp-horas'), 2);
        document.getElementById('gh-imp-save')?.addEventListener('click', async () => {
            const rendId = Number(document.getElementById('gh-imp-rend').value);
            const r = impRends.find((x) => x.id === rendId);
            const bloque = document.getElementById('gh-imp-bloque').value.trim();
            const unid = GH.evalExcelExpr(document.getElementById('gh-imp-unid').value);
            const hrs = GH.evalExcelExpr(document.getElementById('gh-imp-horas').value);
            const obs = document.getElementById('gh-imp-obs').value.trim() || '[EJECUCION IMPREVISTA]';
            if (!r || !Number.isFinite(unid) || unid <= 0 || !Number.isFinite(hrs) || hrs <= 0) {
                return GH.toast('Completa labor, unidades y horas', 'warning');
            }

            // Crear planificación en 0h + ejecución real
            const planCreado = await GH.api.createPlanificacion({
                semanaId: semActual.id,
                actividadId: r.actividadId,
                bloque: bloque || 'IMPREVISTO',
                unidadesPlanificadas: 0,
                rendimientoUsado: r.rendimiento,
                horasAjustadas: 0,
            });
            await GH.api.createEjecucion({
                planificacionId: planCreado.id,
                fecha: fechaSel,
                horasReales: hrs,
                unidadesReales: unid,
                observacion: obs,
            });
            impModal?.hide();
            GH.toast('Actividad imprevista registrada', 'success');
            GH.updateHeaderStatus();
            render();
        });
    }

    await render();
});
