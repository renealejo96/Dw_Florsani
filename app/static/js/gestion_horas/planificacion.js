/* Vistas Planificación Semana Actual y Semana Siguiente — Gestión de Horas (Florsani ERP) */
function _registerPlanView(viewName, mode) {
    GH.registerView(viewName, async (root) => {
        const [semana, semanaActual, grupos] = await Promise.all([
            mode === 'actual' ? GH.api.getSemanaActual().catch(() => null) : GH.api.getSemanaSiguiente().catch(() => null),
            GH.api.getSemanaActual().catch(() => null),
            GH.api.getGrupos().catch(() => []),
        ]);

        if (!semana) {
            root.innerHTML = `<div class="alert alert-warning">No hay semana configurada para <strong>${mode === 'actual' ? 'Semana Actual' : 'Semana Siguiente'}</strong>.</div>`;
            return;
        }

        const cerrada = Boolean(semana.planificacionCerrada || semana.estado === 'CERRADA');
        let grupoActivo = window[`_ghPlanGrupo_${mode}`] || (grupos.includes('COSECHA') ? 'COSECHA' : grupos[0] || '');
        let cultivoActivo = window[`_ghPlanCultivo_${mode}`] || '';
        let laborActivaId = window[`_ghPlanLabor_${mode}`] || null;
        let rendimientosGrupo = [];
        let planItems = [];
        let draftRows = [{ bloque: '', cantidad: '' }];
        let selectedIds = new Set();
        let editingPlanIds = new Set();
        let filtroSavedCultivo = '';

        async function loadData() {
            planItems = await GH.api.getPlanificacionSemana(semana.codigoAass).catch(() => []);
            rendimientosGrupo = grupoActivo ? await GH.api.getRendimientosGrupo(grupoActivo).catch(() => []) : [];
        }

        function calcHorasNormal(cantidad, rend) {
            const c = GH.evalExcelExpr(cantidad);
            const r = parseFloat(rend);
            if (!c || c <= 0 || !r || r <= 0) return 0;
            return c / r;
        }

        function calcHorasCosecha(tallos, tpm, mallasHora) {
            const t = GH.evalExcelExpr(tallos);
            const tm = parseFloat(tpm) || 25;
            const mh = parseFloat(mallasHora);
            if (!t || t <= 0 || !mh || mh <= 0) return 0;
            return (t / tm) / mh;
        }

        async function render() {
            await loadData();
            const isCosecha = grupoActivo.toUpperCase() === 'COSECHA';
            const totalSemana = planItems.reduce((s, p) => s + GH.getHorasPlan(p), 0);
            const itemsGrupo = planItems.filter((p) => GH.getGrupoPlan(p) === grupoActivo.toUpperCase());
            const totalGrupo = itemsGrupo.reduce((s, p) => s + GH.getHorasPlan(p), 0);

            // Cultivos del grupo
            const cultivosMap = new Map();
            rendimientosGrupo.forEach((r) => {
                if (!cultivosMap.has(r.productoCodigo)) {
                    cultivosMap.set(r.productoCodigo, { codigo: r.productoCodigo, nombre: r.producto });
                }
            });
            const cultivos = Array.from(cultivosMap.values());
            if (!isCosecha && cultivos.length && !cultivos.some((c) => c.codigo === cultivoActivo)) {
                cultivoActivo = cultivos[0].codigo;
            }
            const laboresCultivo = rendimientosGrupo.filter((r) => r.productoCodigo === cultivoActivo);
            if (!isCosecha && laboresCultivo.length && !laboresCultivo.some((l) => l.id === laborActivaId)) {
                laborActivaId = laboresCultivo[0].id;
            }
            const laborSel = laboresCultivo.find((l) => l.id === laborActivaId) || null;

            // Agrupar items guardados por cultivo, ordenados alfabéticamente por Cultivo -> Labor -> Bloque
            const savedByCultivo = {};
            itemsGrupo.forEach((p) => {
                const cNom = p.actividad?.producto?.nombre || 'General';
                if (!savedByCultivo[cNom]) savedByCultivo[cNom] = [];
                savedByCultivo[cNom].push(p);
            });
            const savedCultivosOrdenados = Object.keys(savedByCultivo).sort((a, b) => a.localeCompare(b));
            savedCultivosOrdenados.forEach((cNom) => {
                savedByCultivo[cNom].sort((a, b) => {
                    const la = (a.actividad?.nombre || '').localeCompare(b.actividad?.nombre || '');
                    if (la !== 0) return la;
                    return String(a.bloque || a.valvulas || '').localeCompare(String(b.bloque || b.valvulas || ''), undefined, { numeric: true });
                });
            });
            if (filtroSavedCultivo && !savedCultivosOrdenados.includes(filtroSavedCultivo)) {
                filtroSavedCultivo = '';
            }

            root.innerHTML = `
                <!-- Banner de semana -->
                <div class="gh-card p-3 mb-3 border-start border-4 ${mode === 'actual' ? 'border-success' : 'border-warning'}">
                    <div class="d-flex flex-wrap justify-content-between align-items-center gap-2">
                        <div>
                            <div class="d-flex align-items-center gap-2">
                                <span class="badge ${mode === 'actual' ? 'bg-success' : 'bg-warning text-dark'}">Sem ${GH.esc(semana.codigoAass)}</span>
                                <span class="fw-bold">${semana.fechaInicio} al ${semana.fechaFin}</span>
                                <span class="badge bg-light text-dark border">${GH.esc(semana.estado)}</span>
                            </div>
                            <div class="small text-muted mt-1">
                                Total Semana: <strong class="tabular-nums text-dark">${GH.fmtNum(totalSemana, 2)} h</strong> &bull;
                                Grupo ${GH.esc(grupoActivo || '-')}: <strong class="tabular-nums text-success">${GH.fmtNum(totalGrupo, 2)} h</strong>
                            </div>
                        </div>
                        <div class="d-flex gap-2 flex-wrap">
                            ${mode === 'siguiente' && !cerrada && semanaActual ? `
                                <button class="btn btn-outline-primary btn-sm fw-semibold" id="gh-btn-copiar-sem">
                                    <i class="fa-solid fa-copy me-1"></i>Copiar Plan de Sem. ${GH.esc(semanaActual.codigoAass)}
                                </button>
                            ` : ''}
                            ${mode === 'siguiente' && window.GH_CONFIG.esAdmin && !cerrada ? `
                                <button class="btn btn-success btn-sm fw-semibold" id="gh-btn-autorizar-sem">
                                    <i class="fa-solid fa-check-double me-1"></i>Autorizar y Activar Semana
                                </button>
                            ` : ''}
                            <button class="btn btn-outline-secondary btn-sm" id="gh-btn-recalc">
                                <i class="fa-solid fa-calculator me-1"></i>Recalcular Totales
                            </button>
                        </div>
                    </div>
                </div>

                <!-- Selector de Actividad Madre (Grupo) -->
                <div class="gh-card p-3 mb-3">
                    <div class="small text-uppercase fw-bold text-muted mb-2">1. Actividad Madre (Grupo)</div>
                    <div class="d-flex flex-wrap gap-2">
                        ${grupos.map((g) => `
                            <button type="button" class="gh-chip-btn ${g === grupoActivo ? 'active' : ''}" data-grupo="${GH.esc(g)}">${GH.esc(g)}</button>
                        `).join('')}
                    </div>

                    ${!cerrada ? (isCosecha ? `
                        <!-- Formulario COSECHA -->
                        <hr class="my-3">
                        <div class="d-flex justify-content-between align-items-center mb-2">
                            <div class="small text-uppercase fw-bold text-success">2. Proyección de Tallos por Cultivo (COSECHA)</div>
                            <button class="btn btn-success btn-sm fw-semibold" id="gh-btn-save-all-cosecha">
                                <i class="fa-solid fa-floppy-disk me-1"></i>Guardar Todo Cosecha
                            </button>
                        </div>
                        <div class="table-responsive">
                            <table class="table table-sm table-hover gh-table mb-0">
                                <thead>
                                    <tr>
                                        <th>Cultivo</th>
                                        <th class="text-end">Tallos / Malla</th>
                                        <th class="text-end">Rendimiento (m/h · tallos/h)</th>
                                        <th style="width:170px;">Tallos Planificados</th>
                                        <th class="text-end">Mallas Est.</th>
                                        <th class="text-end">Horas Est.</th>
                                        <th class="text-end">Acción</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    ${rendimientosGrupo.map((r) => {
                                        const tallosHora = Number(r.rendimiento || 0) * Number(r.tallosPorMalla || 25);
                                        return `
                                        <tr data-rend-id="${r.id}">
                                            <td class="fw-bold">${GH.esc(r.producto)} <span class="text-muted small">(${GH.esc(r.labor)})</span></td>
                                            <td class="text-end tabular-nums">${r.tallosPorMalla}</td>
                                            <td class="text-end tabular-nums">
                                                <span class="fw-semibold">${GH.fmtNum(r.rendimiento, 2)} m/h</span>
                                                <div class="text-muted" style="font-size:0.70rem;">(${GH.fmtNum(tallosHora, 0)} tallos/h)</div>
                                            </td>
                                            <td>
                                                <input type="text" inputmode="decimal" autocomplete="off" class="form-control form-control-sm text-end tabular-nums gh-cos-tallos"
                                                       data-act-id="${r.actividadId}" data-tpm="${r.tallosPorMalla}" data-rend="${r.rendimiento}"
                                                       placeholder="Ej: 15000 o +5000+3000" title="Acepta fórmulas estilo Excel (ej: +5000+3000 o =200*25)">
                                            </td>
                                            <td class="text-end tabular-nums text-secondary gh-cos-mallas">0</td>
                                            <td class="text-end tabular-nums fw-bold text-success gh-cos-horas">0.00 h</td>
                                            <td class="text-end">
                                                <button class="btn btn-outline-success btn-sm gh-btn-save-cos"
                                                        data-act-id="${r.actividadId}" data-tpm="${r.tallosPorMalla}" data-rend="${r.rendimiento}">
                                                    <i class="fa-solid fa-floppy-disk"></i>
                                                </button>
                                            </td>
                                        </tr>`;
                                    }).join('')}
                                </tbody>
                                <tfoot>
                                    <tr class="table-success fw-bold">
                                        <td colspan="3" class="text-uppercase small">TOTAL PROYECCIÓN COSECHA (TODOS LOS CULTIVOS)</td>
                                        <td class="text-end tabular-nums" id="gh-cos-tot-tallos">0 tallos</td>
                                        <td class="text-end tabular-nums" id="gh-cos-tot-mallas">0 mallas</td>
                                        <td class="text-end tabular-nums text-success" id="gh-cos-tot-horas">0.00 h</td>
                                        <td></td>
                                    </tr>
                                </tfoot>
                            </table>
                        </div>
                    ` : `
                        <!-- Formulario General (No Cosecha) -->
                        <hr class="my-3">
                        <div class="small text-uppercase fw-bold text-muted mb-2">2. Cultivo</div>
                        <div class="d-flex flex-wrap gap-2 mb-3">
                            ${cultivos.map((c) => `
                                <button type="button" class="gh-chip-btn cultivo ${c.codigo === cultivoActivo ? 'active' : ''}" data-cultivo="${GH.esc(c.codigo)}">${GH.esc(c.nombre)}</button>
                            `).join('')}
                        </div>

                        <div class="small text-uppercase fw-bold text-muted mb-2">3. Labor Específica</div>
                        <div class="d-flex flex-wrap gap-2 mb-3">
                            ${laboresCultivo.map((l) => `
                                <button type="button" class="gh-chip-btn ${l.id === laborActivaId ? 'active' : ''}" data-labor-id="${l.id}">
                                    ${GH.esc(l.labor)} <span class="opacity-75 ms-1 tabular-nums">(${GH.fmtNum(l.rendimiento, 2)} ${GH.esc(l.unidadAbrev)})</span>
                                </button>
                            `).join('')}
                        </div>

                        ${laborSel ? `
                            <div class="p-3 rounded-3 bg-light border">
                                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2">
                                    <div class="fw-bold small">
                                        Ingreso rápido: <span class="text-success">${GH.esc(laborSel.producto)} &bull; ${GH.esc(laborSel.labor)}</span>
                                        <span class="badge bg-white text-dark border ms-1 tabular-nums">${GH.fmtNum(laborSel.rendimiento, 2)} ${GH.esc(laborSel.unidadAbrev)}</span>
                                    </div>
                                    <div class="d-flex gap-2">
                                        <button type="button" class="btn btn-outline-secondary btn-sm" id="gh-btn-add-row">
                                            <i class="fa-solid fa-plus me-1"></i>+ Bloque
                                        </button>
                                        <button type="button" class="btn btn-success btn-sm fw-semibold" id="gh-btn-save-all-rows">
                                            <i class="fa-solid fa-floppy-disk me-1"></i>Guardar Todo
                                        </button>
                                    </div>
                                </div>
                                <div class="table-responsive">
                                    <table class="table table-sm mb-0 align-middle">
                                        <thead>
                                            <tr class="small text-muted">
                                                <th style="width:180px;">Bloque / Módulo</th>
                                                <th style="width:170px;">Cantidad (${GH.esc(laborSel.unidad)})</th>
                                                <th class="text-end" style="width:120px;">Horas Calc.</th>
                                                <th class="text-end" style="width:110px;">Acciones</th>
                                            </tr>
                                        </thead>
                                        <tbody id="gh-draft-tbody">
                                            ${draftRows.map((row, idx) => {
                                                const hrs = calcHorasNormal(row.cantidad, laborSel.rendimiento);
                                                return `
                                                    <tr data-idx="${idx}">
                                                        <td>
                                                            <input type="text" list="gh-list-bloques" class="form-control form-control-sm gh-draft-bloque"
                                                                   value="${GH.esc(row.bloque)}" placeholder="Ej: 11, 51K">
                                                        </td>
                                                        <td>
                                                            <input type="text" inputmode="decimal" autocomplete="off" class="form-control form-control-sm text-end tabular-nums gh-draft-cant"
                                                                   value="${GH.esc(row.cantidad)}" placeholder="Ej: 20 o +10+5" title="Acepta fórmulas estilo Excel (ej: +10+5)">
                                                        </td>
                                                        <td class="text-end tabular-nums fw-bold text-success gh-draft-hrs">${GH.fmtNum(hrs, 2)} h</td>
                                                        <td class="text-end">
                                                            <button type="button" class="btn btn-outline-success btn-sm gh-draft-save" title="Guardar fila"><i class="fa-solid fa-check"></i></button>
                                                            <button type="button" class="btn btn-outline-danger btn-sm gh-draft-del" title="Quitar"><i class="fa-solid fa-trash"></i></button>
                                                        </td>
                                                    </tr>
                                                `;
                                            }).join('')}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        ` : ''}
                    `) : '<div class="alert alert-secondary mt-3 mb-0 small"><i class="fa-solid fa-lock me-2"></i>Semana cerrada: solo lectura.</div>'}
                </div>

                <!-- Tabla de Planificación Guardada -->
                <div class="gh-card p-3">
                    ${(() => {
                        const allSavedGrp = Object.values(savedByCultivo).flat();
                        const totUnidGrp = allSavedGrp.reduce((s, x) => s + Number(x.unidadesPlanificadas || 0), 0);
                        const totHPlanGrp = allSavedGrp.reduce((s, x) => s + GH.getHorasPlan(x), 0);
                        const totHEjecGrp = allSavedGrp.reduce((s, x) => s + Number(x.horasEjecutadas || 0), 0);
                        const totMallasGrp = isCosecha ? allSavedGrp.reduce((s, x) => {
                            const tpm = Number(x.actividad?.producto?.tallosPorMalla || 25);
                            return s + (tpm > 0 ? Number(x.unidadesPlanificadas || 0) / tpm : 0);
                        }, 0) : 0;
                        return `
                    <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
                        <div>
                            <h6 class="fw-bold mb-0"><i class="fa-solid fa-list-check text-success me-2"></i>Actividades Planificadas (${GH.esc(grupoActivo || 'Todas')})</h6>
                            ${allSavedGrp.length ? `
                                <div class="d-flex flex-wrap gap-2 mt-1">
                                    <span class="badge bg-success-subtle text-success border border-success-subtle tabular-nums">
                                        Total ${isCosecha ? 'Tallos' : 'Unidades'}: <strong>${GH.fmtNum(totUnidGrp, isCosecha ? 0 : 1)}</strong>
                                    </span>
                                    ${isCosecha ? `
                                        <span class="badge bg-light text-dark border tabular-nums">
                                            Mallas Est.: <strong>${GH.fmtNum(totMallasGrp, 0)}</strong>
                                        </span>
                                    ` : ''}
                                    <span class="badge bg-primary-subtle text-primary border border-primary-subtle tabular-nums">
                                        Total Horas Plan: <strong>${GH.fmtNum(totHPlanGrp, 2)} h</strong>
                                    </span>
                                    <span class="badge bg-info-subtle text-info-emphasis border border-info-subtle tabular-nums">
                                        Horas Ejec.: <strong>${GH.fmtNum(totHEjecGrp, 2)} h</strong>
                                    </span>
                                </div>
                            ` : ''}
                        </div>
                        ${!cerrada && selectedIds.size > 0 ? `
                            <button class="btn btn-danger btn-sm" id="gh-btn-del-selected">
                                <i class="fa-solid fa-trash me-1"></i>Eliminar Seleccionados (${selectedIds.size})
                            </button>
                        ` : ''}
                    </div>`;
                    })()}
                    ${savedCultivosOrdenados.length > 1 ? `
                        <div class="d-flex flex-wrap align-items-center gap-1 mb-3">
                            <span class="small text-muted fw-bold me-1">Filtrar cultivo:</span>
                            <button type="button" class="gh-chip-btn ${!filtroSavedCultivo ? 'active' : ''}" data-saved-cultivo="">
                                Todos (${savedCultivosOrdenados.length})
                            </button>
                            ${savedCultivosOrdenados.map((cn) => `
                                <button type="button" class="gh-chip-btn cultivo ${filtroSavedCultivo === cn ? 'active' : ''}" data-saved-cultivo="${GH.esc(cn)}">
                                    ${GH.esc(cn)} <span class="opacity-75 ms-1">(${savedByCultivo[cn].length})</span>
                                </button>
                            `).join('')}
                        </div>
                    ` : ''}
                    ${savedCultivosOrdenados.length ? savedCultivosOrdenados
                        .filter((cNom) => !filtroSavedCultivo || cNom === filtroSavedCultivo)
                        .map((cNom) => {
                        const list = savedByCultivo[cNom];
                        const subH = list.reduce((s, x) => s + GH.getHorasPlan(x), 0);
                        const subUnid = list.reduce((s, x) => s + Number(x.unidadesPlanificadas || 0), 0);
                        return `
                            <div class="border rounded-3 mb-3 overflow-hidden">
                                <div class="bg-light px-3 py-2 d-flex justify-content-between align-items-center border-bottom">
                                    <span class="fw-bold text-dark">
                                        <i class="fa-solid fa-seedling text-success me-2"></i>${GH.esc(cNom)}
                                        <span class="badge bg-secondary-subtle text-dark ms-1">${list.length}</span>
                                        <span class="text-muted small fw-normal ms-2 tabular-nums">(${GH.fmtNum(subUnid, isCosecha ? 0 : 1)} ${isCosecha ? 'tallos' : 'u'})</span>
                                    </span>
                                    <span class="fw-bold tabular-nums text-success">${GH.fmtNum(subH, 2)} h</span>
                                </div>
                                <div class="table-responsive">
                                    <table class="table table-sm table-hover gh-table mb-0">
                                        <thead>
                                            <tr>
                                                ${!cerrada ? '<th style="width:32px;"></th>' : ''}
                                                <th>Labor</th>
                                                ${!isCosecha ? '<th>Bloque</th>' : ''}
                                                <th class="text-end">${isCosecha ? 'Tallos Plan' : 'Unidades Plan'}</th>
                                                <th class="text-end">Rendimiento</th>
                                                <th class="text-end">Horas Plan</th>
                                                <th class="text-end">Horas Ejec.</th>
                                                ${!cerrada ? '<th class="text-end" style="width:140px;">Acciones</th>' : ''}
                                            </tr>
                                        </thead>
                                        <tbody>
                                            ${list.map((p) => {
                                                const isEditing = !cerrada && editingPlanIds.has(p.id);
                                                const bloqueTxt = p.bloque || p.valvulas || '-';
                                                return `
                                                <tr data-plan-id="${p.id}" class="${isEditing ? 'table-warning' : ''}">
                                                    ${!cerrada ? `<td><input type="checkbox" class="form-check-input gh-plan-chk" value="${p.id}" ${selectedIds.has(p.id) ? 'checked' : ''}></td>` : ''}
                                                    <td class="fw-semibold">${GH.esc(p.actividad?.nombre || '')}</td>
                                                    ${!isCosecha ? `
                                                    <td>
                                                        ${isEditing
                                                            ? `<input type="text" list="gh-list-bloques" class="form-control form-control-sm gh-edit-bloque" style="max-width:110px;" value="${GH.esc(p.bloque || p.valvulas || '')}">`
                                                            : `<span class="badge bg-light text-dark border font-monospace">${GH.esc(bloqueTxt)}</span>`}
                                                    </td>` : ''}
                                                    <td class="text-end">
                                                        ${isEditing
                                                            ? `<input type="text" inputmode="decimal" autocomplete="off" class="form-control form-control-sm text-end tabular-nums gh-edit-unid ms-auto" style="max-width:130px;" value="${p.unidadesPlanificadas ?? 0}" title="Acepta fórmulas estilo Excel (ej: +200+400)">`
                                                            : `<span class="fw-semibold tabular-nums">${GH.fmtNum(p.unidadesPlanificadas ?? 0, isCosecha ? 0 : 1)}</span>`}
                                                    </td>
                                                    <td class="text-end tabular-nums text-muted">${GH.fmtNum(p.rendimientoUsado, 2)}${isCosecha ? ' m/h' : ''}</td>
                                                    <td class="text-end tabular-nums fw-bold text-primary">${GH.fmtNum(GH.getHorasPlan(p), 2)} h</td>
                                                    <td class="text-end tabular-nums fw-bold text-success">${GH.fmtNum(p.horasEjecutadas, 2)} h</td>
                                                    ${!cerrada ? `
                                                        <td class="text-end text-nowrap">
                                                            ${isEditing ? `
                                                                <button class="btn btn-success btn-sm gh-btn-upd-plan" title="Guardar cambios"><i class="fa-solid fa-check"></i></button>
                                                                <button class="btn btn-outline-secondary btn-sm gh-btn-cancel-edit" title="Cancelar edición"><i class="fa-solid fa-xmark"></i></button>
                                                            ` : `
                                                                <button class="btn btn-outline-primary btn-sm gh-btn-edit-plan" title="Editar fila"><i class="fa-solid fa-pen-to-square"></i></button>
                                                                <button class="btn btn-outline-danger btn-sm gh-btn-del-plan" title="Eliminar"><i class="fa-solid fa-trash"></i></button>
                                                            `}
                                                        </td>
                                                    ` : ''}
                                                </tr>`;
                                            }).join('')}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        `;
                    }).join('') : '<div class="text-center text-muted py-4 small">No hay actividades planificadas en este grupo todavía.</div>'}
                </div>
            `;

            // Bind eventos de tabs
            root.querySelectorAll('[data-grupo]').forEach((btn) => {
                btn.addEventListener('click', () => {
                    grupoActivo = btn.dataset.grupo;
                    window[`_ghPlanGrupo_${mode}`] = grupoActivo;
                    draftRows = [{ bloque: '', cantidad: '' }];
                    selectedIds.clear();
                    render();
                });
            });
            root.querySelectorAll('[data-cultivo]').forEach((btn) => {
                btn.addEventListener('click', () => {
                    cultivoActivo = btn.dataset.cultivo;
                    window[`_ghPlanCultivo_${mode}`] = cultivoActivo;
                    laborActivaId = null;
                    draftRows = [{ bloque: '', cantidad: '' }];
                    render();
                });
            });
            root.querySelectorAll('[data-labor-id]').forEach((btn) => {
                btn.addEventListener('click', () => {
                    laborActivaId = Number(btn.dataset.laborId);
                    window[`_ghPlanLabor_${mode}`] = laborActivaId;
                    draftRows = [{ bloque: '', cantidad: '' }];
                    render();
                });
            });

            // Copiar / Autorizar / Recalcular
            document.getElementById('gh-btn-copiar-sem')?.addEventListener('click', async () => {
                if (!confirm(`¿Copiar la planificación de la semana ${semanaActual.codigoAass} hacia ${semana.codigoAass}?`)) return;
                const res = await GH.api.copiarPlanificacion(semanaActual.codigoAass, semana.codigoAass);
                GH.toast(res.mensaje || 'Planificación copiada', 'success');
                render();
            });
            document.getElementById('gh-btn-autorizar-sem')?.addEventListener('click', async () => {
                if (!confirm(`¿Autorizar la semana ${semana.codigoAass} como EN_EJECUCION? Esto cerrará la semana activa anterior.`)) return;
                await GH.api.cambiarEstadoSemana(semana.codigoAass, 'EN_EJECUCION');
                GH.toast(`Semana ${semana.codigoAass} activada en ejecución`, 'success');
                window.location.href = '/gestion-horas/planificacion';
            });
            document.getElementById('gh-btn-recalc')?.addEventListener('click', async () => {
                await GH.api.recalcularTodo();
                GH.toast('Totales recalculados', 'success');
                render();
            });

            // Eventos COSECHA (con suma total en vivo de tallos, mallas y horas)
            const recalcTotalesCosechaForm = () => {
                let sumT = 0, sumM = 0, sumH = 0;
                root.querySelectorAll('.gh-cos-tallos').forEach((el) => {
                    const tVal = GH.evalExcelExpr(el.value);
                    const t = Number.isFinite(tVal) && tVal > 0 ? tVal : 0;
                    const tpm = parseFloat(el.dataset.tpm) || 25;
                    const m = t > 0 && tpm > 0 ? (t / tpm) : 0;
                    const h = calcHorasCosecha(t, tpm, el.dataset.rend);
                    sumT += t;
                    sumM += m;
                    sumH += h;
                });
                const elT = document.getElementById('gh-cos-tot-tallos');
                const elM = document.getElementById('gh-cos-tot-mallas');
                const elH = document.getElementById('gh-cos-tot-horas');
                if (elT) elT.textContent = `${GH.fmtNum(sumT, 0)} tallos`;
                if (elM) elM.textContent = `${GH.fmtNum(sumM, 0)} mallas`;
                if (elH) elH.textContent = `${GH.fmtNum(sumH, 2)} h`;
            };
            root.querySelectorAll('.gh-cos-tallos').forEach((inp) => {
                GH.bindExcelInput(inp, 0);
                inp.addEventListener('input', () => {
                    const tVal = GH.evalExcelExpr(inp.value);
                    const t = Number.isFinite(tVal) && tVal > 0 ? tVal : 0;
                    const tpm = parseFloat(inp.dataset.tpm) || 25;
                    const m = t > 0 && tpm > 0 ? (t / tpm) : 0;
                    const h = calcHorasCosecha(t, tpm, inp.dataset.rend);
                    const tr = inp.closest('tr');
                    const mCell = tr.querySelector('.gh-cos-mallas');
                    const hCell = tr.querySelector('.gh-cos-horas');
                    if (mCell) mCell.textContent = GH.fmtNum(m, 0);
                    if (hCell) hCell.textContent = `${GH.fmtNum(h, 2)} h`;
                    recalcTotalesCosechaForm();
                });
            });
            root.querySelectorAll('.gh-btn-save-cos').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    const tr = btn.closest('tr');
                    const tallos = GH.evalExcelExpr(tr.querySelector('.gh-cos-tallos').value);
                    if (!Number.isFinite(tallos) || tallos <= 0) return GH.toast('Ingresa cantidad de tallos > 0', 'warning');
                    const h = calcHorasCosecha(tallos, btn.dataset.tpm, btn.dataset.rend);
                    await GH.api.createPlanificacion({
                        semanaId: semana.id,
                        actividadId: Number(btn.dataset.actId),
                        bloque: null,
                        unidadesPlanificadas: Math.round(tallos),
                        rendimientoUsado: Number(btn.dataset.rend),
                        horasAjustadas: Number(h.toFixed(3)),
                    });
                    GH.toast('Proyección de cosecha guardada', 'success');
                    render();
                });
            });
            document.getElementById('gh-btn-save-all-cosecha')?.addEventListener('click', async () => {
                let count = 0;
                for (const inp of root.querySelectorAll('.gh-cos-tallos')) {
                    const tallos = GH.evalExcelExpr(inp.value);
                    if (Number.isFinite(tallos) && tallos > 0) {
                        const h = calcHorasCosecha(tallos, inp.dataset.tpm, inp.dataset.rend);
                        await GH.api.createPlanificacion({
                            semanaId: semana.id,
                            actividadId: Number(inp.dataset.actId),
                            bloque: null,
                            unidadesPlanificadas: Math.round(tallos),
                            rendimientoUsado: Number(inp.dataset.rend),
                            horasAjustadas: Number(h.toFixed(3)),
                        });
                        count++;
                    }
                }
                if (count > 0) {
                    GH.toast(`Guardadas ${count} proyecciones de cosecha`, 'success');
                    render();
                } else {
                    GH.toast('Ingresa al menos un valor de tallos', 'warning');
                }
            });

            // Eventos Draft Normal
            document.getElementById('gh-btn-add-row')?.addEventListener('click', () => {
                draftRows.push({ bloque: '', cantidad: '' });
                render();
            });
            root.querySelectorAll('#gh-draft-tbody tr').forEach((tr) => {
                const idx = Number(tr.dataset.idx);
                const inBloque = tr.querySelector('.gh-draft-bloque');
                const inCant = tr.querySelector('.gh-draft-cant');
                const hrsCell = tr.querySelector('.gh-draft-hrs');

                GH.bindExcelInput(inCant, 2);
                inBloque?.addEventListener('input', () => { draftRows[idx].bloque = inBloque.value; });
                inCant?.addEventListener('input', () => {
                    draftRows[idx].cantidad = inCant.value;
                    if (hrsCell && laborSel) {
                        hrsCell.textContent = `${GH.fmtNum(calcHorasNormal(inCant.value, laborSel.rendimiento), 2)} h`;
                    }
                });
                tr.querySelector('.gh-draft-del')?.addEventListener('click', () => {
                    if (draftRows.length > 1) draftRows.splice(idx, 1);
                    else draftRows[0] = { bloque: '', cantidad: '' };
                    render();
                });
                tr.querySelector('.gh-draft-save')?.addEventListener('click', async () => {
                    const b = (inBloque.value || '').trim();
                    const c = GH.evalExcelExpr(inCant.value);
                    if (!b || !Number.isFinite(c) || c <= 0) return GH.toast('Completa bloque y cantidad > 0', 'warning');
                    await GH.api.createPlanificacion({
                        semanaId: semana.id,
                        actividadId: laborSel.actividadId,
                        bloque: b,
                        unidadesPlanificadas: Number(c.toFixed(2)),
                        rendimientoUsado: laborSel.rendimiento,
                    });
                    draftRows.splice(idx, 1);
                    if (!draftRows.length) draftRows.push({ bloque: '', cantidad: '' });
                    GH.toast('Actividad planificada', 'success');
                    render();
                });
            });
            document.getElementById('gh-btn-save-all-rows')?.addEventListener('click', async () => {
                if (!laborSel) return;
                const valid = draftRows.filter((r) => {
                    const v = GH.evalExcelExpr(r.cantidad);
                    return (r.bloque || '').trim() && Number.isFinite(v) && v > 0;
                });
                if (!valid.length) return GH.toast('Completa al menos una fila con bloque y cantidad', 'warning');
                for (const r of valid) {
                    const c = GH.evalExcelExpr(r.cantidad);
                    await GH.api.createPlanificacion({
                        semanaId: semana.id,
                        actividadId: laborSel.actividadId,
                        bloque: r.bloque.trim(),
                        unidadesPlanificadas: Number(c.toFixed(2)),
                        rendimientoUsado: laborSel.rendimiento,
                    });
                }
                draftRows = [{ bloque: '', cantidad: '' }];
                GH.toast(`Guardadas ${valid.length} actividades`, 'success');
                render();
            });

            // Eventos tabla guardada
            root.querySelectorAll('[data-saved-cultivo]').forEach((btn) => {
                btn.addEventListener('click', () => {
                    filtroSavedCultivo = btn.dataset.savedCultivo || '';
                    render();
                });
            });
            root.querySelectorAll('.gh-plan-chk').forEach((chk) => {
                chk.addEventListener('change', () => {
                    const id = Number(chk.value);
                    if (chk.checked) selectedIds.add(id); else selectedIds.delete(id);
                    render();
                });
            });
            document.getElementById('gh-btn-del-selected')?.addEventListener('click', async () => {
                if (!confirm(`¿Eliminar ${selectedIds.size} actividades planificadas?`)) return;
                for (const id of selectedIds) await GH.api.deletePlanificacion(id);
                selectedIds.clear();
                editingPlanIds.clear();
                GH.toast('Actividades eliminadas', 'success');
                render();
            });
            root.querySelectorAll('.gh-btn-edit-plan').forEach((btn) => {
                btn.addEventListener('click', () => {
                    const id = Number(btn.closest('tr').dataset.planId);
                    editingPlanIds.add(id);
                    render();
                });
            });
            root.querySelectorAll('.gh-btn-cancel-edit').forEach((btn) => {
                btn.addEventListener('click', () => {
                    const id = Number(btn.closest('tr').dataset.planId);
                    editingPlanIds.delete(id);
                    render();
                });
            });
            root.querySelectorAll('.gh-edit-unid').forEach((inp) => {
                GH.bindExcelInput(inp, isCosecha ? 0 : 2);
            });
            root.querySelectorAll('.gh-btn-upd-plan').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    const tr = btn.closest('tr');
                    const id = Number(tr.dataset.planId);
                    const bloqueInp = tr.querySelector('.gh-edit-bloque');
                    const unidVal = GH.evalExcelExpr(tr.querySelector('.gh-edit-unid').value);
                    if (!Number.isFinite(unidVal) || unidVal < 0) return GH.toast('Ingresa una cantidad válida', 'warning');
                    const payload = {
                        unidadesPlanificadas: isCosecha ? Math.round(unidVal) : Number(unidVal.toFixed(2)),
                    };
                    if (bloqueInp) {
                        payload.bloque = bloqueInp.value.trim();
                    }
                    await GH.api.updatePlanificacion(id, payload);
                    editingPlanIds.delete(id);
                    GH.toast('Planificación actualizada', 'success');
                    render();
                });
            });
            root.querySelectorAll('.gh-btn-del-plan').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    const id = Number(btn.closest('tr').dataset.planId);
                    if (!confirm('¿Eliminar esta actividad planificada?')) return;
                    await GH.api.deletePlanificacion(id);
                    GH.toast('Planificación eliminada', 'success');
                    render();
                });
            });
        }

        await render();
    });
}

_registerPlanView('planificacion', 'actual');
_registerPlanView('planificacion-siguiente', 'siguiente');
