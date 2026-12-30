/* Vista Planificación Diaria — Gestión de Horas (Florsani ERP) */
GH.registerView('planificacion-diaria', async (root) => {
    const semActual = await GH.api.getSemanaActual().catch(() => null);
    if (!semActual) {
        root.innerHTML = '<div class="alert alert-warning">No hay una semana activa en ejecución.</div>';
        return;
    }

    const hoyIso = GH.getLocalIsoDate();
    const weekDates = GH.getWeekDates(semActual);
    let fechaSel = window._ghFechaGlobal || (weekDates.some((d) => d.fecha === hoyIso) ? hoyIso : weekDates[0]?.fecha || hoyIso);
    let grupoActivo = window._ghPdGrupo || '';
    let editingPdIds = new Set();

    function calcularHorasTeoricas(cant, isCosecha, rend, tpm) {
        const u = GH.evalExcelExpr(cant);
        const r = parseFloat(rend);
        if (!Number.isFinite(u) || u <= 0 || !r || r <= 0) return 0;
        if (isCosecha) {
            const mallas = u / (parseFloat(tpm) || 25);
            return mallas / r;
        }
        return u / r;
    }

    function calcularUnidadesDesdeHoras(horas, isCosecha, rend, tpm) {
        const h = parseFloat(horas);
        const r = parseFloat(rend);
        if (!h || h <= 0 || !r || r <= 0) return 0;
        if (isCosecha) {
            return h * r * (parseFloat(tpm) || 25);
        }
        return h * r;
    }

    async function render() {
        const [planItems, diarias, ejecuciones] = await Promise.all([
            GH.api.getPlanificacionSemana(semActual.codigoAass).catch(() => []),
            GH.api.getPlanDiariaSemana(semActual.codigoAass).catch(() => []),
            GH.api.getEjecucionesSemana(semActual.codigoAass).catch(() => []),
        ]);

        const grupos = Array.from(new Set(planItems.map((p) => GH.getGrupoPlan(p)))).sort();
        if (grupos.length && !grupos.includes(grupoActivo)) {
            grupoActivo = grupos.includes('COSECHA') ? 'COSECHA' : grupos[0];
        }

        const isCosecha = grupoActivo === 'COSECHA';
        const totalSemana = planItems.reduce((s, p) => s + GH.getHorasPlan(p), 0);
        const diariasDia = diarias.filter((d) => d.fecha === fechaSel);
        const totalDia = diariasDia.reduce((s, d) => s + Number(d.horasAsignadas || 0), 0);

        // Mapas de consumo por planId en otros días (en unidades y en horas)
        const horasUsadasOtrosDias = {};
        const unidsUsadasOtrosDias = {};
        const asignadoHoyIds = new Set();
        diarias.forEach((d) => {
            if (d.fecha === fechaSel) {
                asignadoHoyIds.add(d.planificacionId);
            } else {
                horasUsadasOtrosDias[d.planificacionId] = (horasUsadasOtrosDias[d.planificacionId] || 0) + Number(d.horasAsignadas || 0);
                const pRef = d.planificacion;
                const esCosP = GH.getGrupoPlan(pRef) === 'COSECHA';
                const uEst = d.unidadesAsignadas != null
                    ? Number(d.unidadesAsignadas)
                    : calcularUnidadesDesdeHoras(d.horasAsignadas, esCosP, pRef?.rendimientoUsado, pRef?.actividad?.producto?.tallosPorMalla);
                unidsUsadasOtrosDias[d.planificacionId] = (unidsUsadasOtrosDias[d.planificacionId] || 0) + uEst;
            }
        });

        const ejecOtrosDias = {};
        const ejecUnidsOtrosDias = {};
        ejecuciones.forEach((e) => {
            if (e.planificacionId && e.fecha !== fechaSel) {
                ejecOtrosDias[e.planificacionId] = (ejecOtrosDias[e.planificacionId] || 0) + Number(e.horasReales || 0);
                ejecUnidsOtrosDias[e.planificacionId] = (ejecUnidsOtrosDias[e.planificacionId] || 0) + Number(e.unidadesReales || 0);
            }
        });

        const pendientes = planItems
            .filter((p) => GH.getGrupoPlan(p) === grupoActivo && !asignadoHoyIds.has(p.id))
            .sort((a, b) => {
                const pa = (a.actividad?.producto?.nombre || '').localeCompare(b.actividad?.producto?.nombre || '');
                if (pa !== 0) return pa;
                const la = (a.actividad?.nombre || '').localeCompare(b.actividad?.nombre || '');
                if (la !== 0) return la;
                return String(a.bloque || a.valvulas || '').localeCompare(String(b.bloque || b.valvulas || ''), undefined, { numeric: true });
            });

        root.innerHTML = `
            <!-- Selector de 7 días -->
            <div class="gh-card p-3 mb-3">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2">
                    <div class="fw-bold small text-uppercase text-muted">Semana ${GH.esc(semActual.codigoAass)} &bull; Plan Diario por Cantidad (Cálculo Teórico de Horas)</div>
                    <div class="d-flex gap-3 small">
                        <span>Plan Semanal: <strong class="tabular-nums text-primary">${GH.fmtNum(totalSemana, 1)} h</strong></span>
                        <span>Asignado ${GH.esc(fechaSel)}: <strong class="tabular-nums text-success">${GH.fmtNum(totalDia, 2)} h</strong></span>
                    </div>
                </div>
                <div class="gh-day-strip">
                    ${weekDates.map((d) => {
                        const hDia = diarias.filter((x) => x.fecha === d.fecha).reduce((s, x) => s + Number(x.horasAsignadas || 0), 0);
                        return `
                            <button type="button" class="gh-day-btn ${d.fecha === fechaSel ? 'active' : ''} ${d.fecha === hoyIso ? 'is-today' : ''}" data-fecha="${d.fecha}">
                                <div class="small fw-bold text-uppercase" style="font-size:0.7rem;">${d.diaCorto}</div>
                                <div class="fs-5 fw-bold lh-1 my-1">${d.num}</div>
                                <div class="tabular-nums" style="font-size:0.7rem;">${GH.fmtNum(hDia, 1)}h</div>
                            </button>
                        `;
                    }).join('')}
                </div>
            </div>

            <!-- Tabs de Grupo + Pendientes de asignar -->
            <div class="gh-card p-3 mb-3">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
                    <div class="d-flex flex-wrap gap-2">
                        ${grupos.length ? grupos.map((g) => `
                            <button type="button" class="gh-chip-btn ${g === grupoActivo ? 'active' : ''}" data-pd-grupo="${GH.esc(g)}">${GH.esc(g)}</button>
                        `).join('') : '<span class="small text-muted">Planifica actividades semanales primero.</span>'}
                    </div>
                    ${pendientes.length ? `
                        <button type="button" class="btn btn-success btn-sm fw-semibold" id="gh-pd-save-all">
                            <i class="fa-solid fa-floppy-disk me-1"></i>Guardar Todo (${GH.esc(fechaSel)})
                        </button>
                    ` : ''}
                </div>

                ${pendientes.length ? `
                    <div class="table-responsive">
                        <table class="table table-sm table-hover gh-table mb-0">
                            <thead>
                                <tr>
                                    <th>Cultivo / Actividad</th>
                                    ${!isCosecha ? '<th>Bloque</th>' : ''}
                                    <th class="text-end">Rendimiento</th>
                                    <th class="text-end">Plan Semanal</th>
                                    <th class="text-end">Saldo Disp.</th>
                                    <th style="width:155px;">${isCosecha ? 'Tallos Plan Día' : 'Cantidad Plan Día'}</th>
                                    <th class="text-end" style="width:110px;">Horas Teór.</th>
                                    <th style="width:160px;">Observación</th>
                                    <th class="text-end">Acción</th>
                                </tr>
                            </thead>
                            <tbody id="gh-pd-pend-tbody">
                                ${pendientes.map((p) => {
                                    const hTot = GH.getHorasPlan(p);
                                    const uTot = Number(p.unidadesPlanificadas || 0);
                                    const rend = Number(p.rendimientoUsado || 0);
                                    const tpm = Number(p.actividad?.producto?.tallosPorMalla || 25);
                                    const usadoH = Math.max(horasUsadasOtrosDias[p.id] || 0, ejecOtrosDias[p.id] || 0);
                                    const saldoH = Math.max(hTot - usadoH, 0);
                                    const usadoU = Math.max(unidsUsadasOtrosDias[p.id] || 0, ejecUnidsOtrosDias[p.id] || 0);
                                    const saldoU = Math.max(uTot - usadoU, 0);
                                    const tallosH = isCosecha ? (rend * tpm) : 0;
                                    return `
                                        <tr data-plan-id="${p.id}" data-is-cosecha="${isCosecha}" data-rend="${rend}" data-tpm="${tpm}">
                                            <td>
                                                <div class="fw-bold">${GH.esc(p.actividad?.producto?.nombre || 'General')}</div>
                                                <div class="small text-muted">${GH.esc(p.actividad?.nombre || '')}</div>
                                            </td>
                                            ${!isCosecha ? `<td><span class="badge bg-light text-dark border font-monospace">${GH.esc(p.bloque || p.valvulas || 'General')}</span></td>` : ''}
                                            <td class="text-end tabular-nums small text-muted">
                                                ${GH.fmtNum(rend, 2)}${isCosecha ? ' m/h' : ''}
                                                ${isCosecha ? `<div style="font-size:0.68rem;">(${GH.fmtNum(tallosH, 0)} t/h)</div>` : ''}
                                            </td>
                                            <td class="text-end tabular-nums">
                                                <div class="fw-semibold">${GH.fmtNum(uTot, isCosecha ? 0 : 1)} ${isCosecha ? 't' : 'u'}</div>
                                                <div class="small text-muted">${GH.fmtNum(hTot, 2)} h</div>
                                            </td>
                                            <td class="text-end tabular-nums">
                                                <div class="fw-bold ${saldoU > 0 ? 'text-success' : 'text-danger'}">${GH.fmtNum(saldoU, isCosecha ? 0 : 1)} ${isCosecha ? 't' : 'u'}</div>
                                                <div class="small text-muted">${GH.fmtNum(saldoH, 2)} h</div>
                                            </td>
                                            <td>
                                                <input type="text" inputmode="decimal" class="form-control form-control-sm text-end tabular-nums gh-pd-unid"
                                                       placeholder="Ej: +200+400" title="Acepta sumas estilo Excel: +200+400 o =200+400">
                                            </td>
                                            <td class="text-end tabular-nums fw-bold text-primary gh-pd-horas-calc">0.00 h</td>
                                            <td>
                                                <input type="text" class="form-control form-control-sm gh-pd-obs" placeholder="Nota opcional">
                                            </td>
                                            <td class="text-end">
                                                <button type="button" class="btn btn-outline-success btn-sm gh-pd-save-one" title="Asignar al día">
                                                    <i class="fa-solid fa-plus"></i>
                                                </button>
                                            </td>
                                        </tr>
                                    `;
                                }).join('')}
                            </tbody>
                            <tfoot>
                                <tr class="table-success fw-bold small">
                                    <td colspan="${isCosecha ? 4 : 5}" class="text-uppercase">TOTAL A ASIGNAR HOY (${GH.esc(grupoActivo)})</td>
                                    <td class="text-end tabular-nums" id="gh-pd-tot-unid">0 ${isCosecha ? 'tallos' : 'u'}</td>
                                    <td class="text-end tabular-nums text-success" id="gh-pd-tot-hrs">0.00 h</td>
                                    <td colspan="2"></td>
                                </tr>
                            </tfoot>
                        </table>
                    </div>
                ` : '<div class="small text-muted py-3 text-center">Todas las actividades de este grupo ya están asignadas para este día o no hay planificación.</div>'}
            </div>

            <!-- Asignaciones del día -->
            <div class="gh-card p-3">
                <h6 class="fw-bold mb-3"><i class="fa-solid fa-calendar-day text-primary me-2"></i>Asignaciones del ${GH.esc(fechaSel)} (${GH.fmtNum(totalDia, 2)} h)</h6>
                ${diariasDia.length ? `
                    <div class="table-responsive">
                        <table class="table table-sm table-hover gh-table mb-0">
                            <thead>
                                <tr>
                                    <th>Grupo</th>
                                    <th>Cultivo / Actividad</th>
                                    <th>Bloque</th>
                                    <th class="text-end">Cantidad Plan Día</th>
                                    <th class="text-end">Horas Teóricas</th>
                                    <th>Observación</th>
                                    <th class="text-end" style="width:120px;">Acciones</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${diariasDia.map((d) => {
                                    const pRef = d.planificacion;
                                    const grpD = GH.getGrupoPlan(pRef);
                                    const esCosD = grpD === 'COSECHA';
                                    const rendD = Number(pRef?.rendimientoUsado || 0);
                                    const tpmD = Number(pRef?.actividad?.producto?.tallosPorMalla || 25);
                                    const unidMostrar = d.unidadesAsignadas != null
                                        ? Number(d.unidadesAsignadas)
                                        : calcularUnidadesDesdeHoras(d.horasAsignadas, esCosD, rendD, tpmD);
                                    const isEd = editingPdIds.has(d.id);
                                    return `
                                    <tr data-pd-id="${d.id}" data-plan-id="${d.planificacionId}" data-is-cosecha="${esCosD}" data-rend="${rendD}" data-tpm="${tpmD}" class="${isEd ? 'table-warning' : ''}">
                                        <td><span class="badge bg-secondary-subtle text-dark">${GH.esc(grpD)}</span></td>
                                        <td>
                                            <strong>${GH.esc(pRef?.actividad?.producto?.nombre || 'General')}</strong> —
                                            ${GH.esc(pRef?.actividad?.nombre || '')}
                                        </td>
                                        <td>${esCosD ? '<span class="text-muted">—</span>' : GH.esc(pRef?.bloque || pRef?.valvulas || '-')}</td>
                                        <td class="text-end tabular-nums">
                                            ${isEd
                                                ? `<input type="text" inputmode="decimal" class="form-control form-control-sm text-end tabular-nums gh-pd-edit-unid ms-auto" style="max-width:130px;" value="${Number(unidMostrar.toFixed(esCosD ? 0 : 2))}" title="Acepta sumas estilo Excel: +200+400">`
                                                : `<strong>${GH.fmtNum(unidMostrar, esCosD ? 0 : 1)}</strong> <span class="text-muted small">${esCosD ? 'tallos' : 'u'}</span>`}
                                        </td>
                                        <td class="text-end tabular-nums fw-bold text-success gh-pd-edit-hrs">${GH.fmtNum(d.horasAsignadas, 2)} h</td>
                                        <td class="small text-muted">
                                            ${isEd
                                                ? `<input type="text" class="form-control form-control-sm gh-pd-edit-obs" value="${GH.esc(d.observacion || '')}">`
                                                : GH.esc(d.observacion || '')}
                                        </td>
                                        <td class="text-end text-nowrap">
                                            ${isEd ? `
                                                <button class="btn btn-success btn-sm gh-pd-upd-save" title="Guardar"><i class="fa-solid fa-check"></i></button>
                                                <button class="btn btn-outline-secondary btn-sm gh-pd-upd-cancel" title="Cancelar"><i class="fa-solid fa-xmark"></i></button>
                                            ` : `
                                                <button class="btn btn-outline-primary btn-sm gh-pd-edit-btn" title="Editar cantidad"><i class="fa-solid fa-pen-to-square"></i></button>
                                                <button class="btn btn-outline-danger btn-sm gh-pd-del" data-id="${d.id}" title="Quitar"><i class="fa-solid fa-trash"></i></button>
                                            `}
                                        </td>
                                    </tr>`;
                                }).join('')}
                            </tbody>
                        </table>
                    </div>
                ` : '<div class="small text-muted text-center py-3">Sin actividades asignadas todavía para esta fecha.</div>'}
            </div>
        `;

        // Selector de día y grupo
        root.querySelectorAll('[data-fecha]').forEach((b) => {
            b.addEventListener('click', () => {
                fechaSel = b.dataset.fecha;
                window._ghFechaGlobal = fechaSel;
                editingPdIds.clear();
                render();
            });
        });
        root.querySelectorAll('[data-pd-grupo]').forEach((b) => {
            b.addEventListener('click', () => {
                grupoActivo = b.dataset.pdGrupo;
                window._ghPdGrupo = grupoActivo;
                render();
            });
        });

        // Recálculo en vivo de horas teóricas al escribir cantidad planificada del día (soporta fórmulas Excel)
        const recalcPendTotales = () => {
            let sumU = 0, sumH = 0;
            root.querySelectorAll('#gh-pd-pend-tbody tr[data-plan-id]').forEach((tr) => {
                const uRaw = GH.evalExcelExpr(tr.querySelector('.gh-pd-unid')?.value);
                const u = Number.isFinite(uRaw) && uRaw > 0 ? uRaw : 0;
                const h = calcularHorasTeoricas(u, tr.dataset.isCosecha === 'true', tr.dataset.rend, tr.dataset.tpm);
                sumU += u;
                sumH += h;
            });
            const elU = document.getElementById('gh-pd-tot-unid');
            const elH = document.getElementById('gh-pd-tot-hrs');
            if (elU) elU.textContent = `${GH.fmtNum(sumU, isCosecha ? 0 : 1)} ${isCosecha ? 'tallos' : 'u'}`;
            if (elH) elH.textContent = `${GH.fmtNum(sumH, 2)} h`;
        };

        root.querySelectorAll('#gh-pd-pend-tbody tr[data-plan-id]').forEach((tr) => {
            const inpU = tr.querySelector('.gh-pd-unid');
            const cellH = tr.querySelector('.gh-pd-horas-calc');
            GH.bindExcelInput(inpU, isCosecha ? 0 : 2);
            inpU?.addEventListener('input', () => {
                const h = calcularHorasTeoricas(inpU.value, tr.dataset.isCosecha === 'true', tr.dataset.rend, tr.dataset.tpm);
                if (cellH) cellH.textContent = `${GH.fmtNum(h, 2)} h`;
                recalcPendTotales();
            });
        });

        root.querySelectorAll('.gh-pd-save-one').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const tr = btn.closest('tr');
                const u = GH.evalExcelExpr(tr.querySelector('.gh-pd-unid').value);
                const obs = tr.querySelector('.gh-pd-obs').value.trim();
                if (!Number.isFinite(u) || u <= 0) return GH.toast(`Ingresa ${isCosecha ? 'tallos' : 'cantidad'} > 0`, 'warning');
                const h = calcularHorasTeoricas(u, tr.dataset.isCosecha === 'true', tr.dataset.rend, tr.dataset.tpm);
                if (h <= 0) return GH.toast('Rendimiento inválido para calcular horas teóricas', 'warning');
                await GH.api.savePlanDiaria({
                    planificacionId: Number(tr.dataset.planId),
                    fecha: fechaSel,
                    unidadesAsignadas: u,
                    horasAsignadas: Number(h.toFixed(3)),
                    observacion: obs || null,
                });
                GH.toast(`Asignado: ${GH.fmtNum(u, isCosecha ? 0 : 1)} (${GH.fmtNum(h, 2)} h teóricas)`, 'success');
                render();
            });
        });

        document.getElementById('gh-pd-save-all')?.addEventListener('click', async () => {
            let count = 0;
            for (const tr of root.querySelectorAll('#gh-pd-pend-tbody tr[data-plan-id]')) {
                const u = GH.evalExcelExpr(tr.querySelector('.gh-pd-unid')?.value);
                if (Number.isFinite(u) && u > 0) {
                    const h = calcularHorasTeoricas(u, tr.dataset.isCosecha === 'true', tr.dataset.rend, tr.dataset.tpm);
                    const obs = tr.querySelector('.gh-pd-obs')?.value.trim();
                    if (h > 0) {
                        await GH.api.savePlanDiaria({
                            planificacionId: Number(tr.dataset.planId),
                            fecha: fechaSel,
                            unidadesAsignadas: u,
                            horasAsignadas: Number(h.toFixed(3)),
                            observacion: obs || null,
                        });
                        count++;
                    }
                }
            }
            if (count > 0) {
                GH.toast(`Guardadas ${count} asignaciones diarias`, 'success');
                render();
            } else {
                GH.toast('Ingresa cantidad en al menos una actividad', 'warning');
            }
        });

        // Edición protegida en Asignaciones del día
        root.querySelectorAll('.gh-pd-edit-btn').forEach((btn) => {
            btn.addEventListener('click', () => {
                editingPdIds.add(Number(btn.closest('tr').dataset.pdId));
                render();
            });
        });
        root.querySelectorAll('.gh-pd-upd-cancel').forEach((btn) => {
            btn.addEventListener('click', () => {
                editingPdIds.delete(Number(btn.closest('tr').dataset.pdId));
                render();
            });
        });
        root.querySelectorAll('.gh-pd-edit-unid').forEach((inp) => {
            const tr = inp.closest('tr');
            GH.bindExcelInput(inp, tr.dataset.isCosecha === 'true' ? 0 : 2);
            inp.addEventListener('input', () => {
                const h = calcularHorasTeoricas(inp.value, tr.dataset.isCosecha === 'true', tr.dataset.rend, tr.dataset.tpm);
                const cell = tr.querySelector('.gh-pd-edit-hrs');
                if (cell) cell.textContent = `${GH.fmtNum(h, 2)} h`;
            });
        });
        root.querySelectorAll('.gh-pd-upd-save').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const tr = btn.closest('tr');
                const pdId = Number(tr.dataset.pdId);
                const u = GH.evalExcelExpr(tr.querySelector('.gh-pd-edit-unid')?.value);
                const obs = tr.querySelector('.gh-pd-edit-obs')?.value.trim() || '';
                if (!Number.isFinite(u) || u <= 0) return GH.toast('Ingresa una cantidad > 0', 'warning');
                const h = calcularHorasTeoricas(u, tr.dataset.isCosecha === 'true', tr.dataset.rend, tr.dataset.tpm);
                await GH.api.savePlanDiaria({
                    planificacionId: Number(tr.dataset.planId),
                    fecha: fechaSel,
                    unidadesAsignadas: u,
                    horasAsignadas: Number(h.toFixed(3)),
                    observacion: obs || null,
                });
                editingPdIds.delete(pdId);
                GH.toast('Asignación diaria actualizada', 'success');
                render();
            });
        });
        root.querySelectorAll('.gh-pd-del').forEach((btn) => {
            btn.addEventListener('click', async () => {
                await GH.api.deletePlanDiaria(Number(btn.dataset.id));
                GH.toast('Asignación eliminada', 'success');
                render();
            });
        });
    }

    await render();
});
