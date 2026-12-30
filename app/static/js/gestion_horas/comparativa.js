/* Vista Comparativa Semanal y Diaria — Gestión de Horas (Florsani ERP) */
GH.registerView('comparativa', async (root) => {
    const [semActual, todasSemanas] = await Promise.all([
        GH.api.getSemanaActual().catch(() => null),
        GH.api.getSemanas().catch(() => []),
    ]);

    const semsVisibles = todasSemanas.filter((s) => s.estado !== 'FUTURA');
    let semCodigo = window._ghCompSem || semActual?.codigoAass || semsVisibles[0]?.codigoAass || '';
    let fechaDia = window._ghCompFecha || GH.getLocalIsoDate();
    let vista = 'semana';

    async function render() {
        const semObj = todasSemanas.find((s) => s.codigoAass === semCodigo) || semActual;
        if (!semObj) {
            root.innerHTML = '<div class="alert alert-warning">Sin semanas disponibles.</div>';
            return;
        }
        if (semObj.fechaInicio && (fechaDia < semObj.fechaInicio || fechaDia > semObj.fechaFin)) {
            fechaDia = semObj.fechaInicio;
        }

        const [compSem, compDia, planItems] = await Promise.all([
            GH.api.getComparativaSemana(semObj.codigoAass).catch(() => null),
            GH.api.getComparativaDia(fechaDia).catch(() => null),
            GH.api.getPlanificacionSemana(semObj.codigoAass).catch(() => []),
        ]);

        // Agrupar planItems por Actividad Madre
        const grupos = {};
        planItems.forEach((p) => {
            const g = GH.getGrupoPlan(p);
            if (!grupos[g]) grupos[g] = [];
            grupos[g].push(p);
        });

        const alerta = compSem?.alerta;
        const alertClass = alerta?.nivel === 'danger' ? 'alert-danger' : alerta?.nivel === 'warning' ? 'alert-warning' : 'alert-success';

        root.innerHTML = `
            <!-- Controles superiores -->
            <div class="gh-card p-3 mb-3">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2">
                    <div class="d-flex align-items-center gap-2 flex-wrap">
                        <label class="small fw-bold text-muted mb-0">Semana:</label>
                        <select class="form-select form-select-sm" style="width:auto;" id="gh-comp-sem-sel">
                            ${semsVisibles.map((s) => `
                                <option value="${GH.esc(s.codigoAass)}" ${s.codigoAass === semObj.codigoAass ? 'selected' : ''}>
                                    Sem ${GH.esc(s.codigoAass)} (${GH.esc(s.estado)})
                                </option>
                            `).join('')}
                        </select>
                        <div class="btn-group btn-group-sm" role="group">
                            <button type="button" class="btn ${vista === 'semana' ? 'btn-success' : 'btn-outline-secondary'}" id="gh-tab-comp-sem">Resumen Semanal</button>
                            <button type="button" class="btn ${vista === 'dia' ? 'btn-success' : 'btn-outline-secondary'}" id="gh-tab-comp-dia">Detalle por Día</button>
                        </div>
                    </div>
                    <a href="/gestion-horas/api/resumen/excel?semana=${encodeURIComponent(semObj.codigoAass)}" class="btn btn-outline-success btn-sm fw-semibold">
                        <i class="fa-solid fa-file-excel me-1"></i>Exportar Excel Sem. ${GH.esc(semObj.codigoAass)}
                    </a>
                </div>
                ${alerta ? `
                    <div class="alert ${alertClass} py-2 px-3 mt-3 mb-0 small fw-semibold d-flex justify-content-between flex-wrap gap-2">
                        <span>${GH.esc(alerta.mensaje)}</span>
                        <span class="tabular-nums">Plan: ${GH.fmtNum(alerta.horasPlanificadas, 1)}h &bull; Real: ${GH.fmtNum(alerta.horasEjecutadas, 1)}h &bull; Avance: ${GH.fmtNum(alerta.porcentajeAvance, 1)}%</span>
                    </div>
                ` : ''}
            </div>

            ${vista === 'semana' ? `
                <!-- Resumen por día de la semana -->
                <div class="gh-card p-3 mb-3">
                    <h6 class="fw-bold mb-3"><i class="fa-solid fa-calendar-week text-primary me-2"></i>Avance Diario — Semana ${GH.esc(semObj.codigoAass)}</h6>
                    <div class="row g-2">
                        ${(compSem?.diasSemana || []).map((d) => `
                            <div class="col-6 col-md-4 col-lg">
                                <div class="p-2 border rounded-3 bg-light h-100 cursor-pointer gh-comp-day-card" data-fecha="${d.fecha}" style="cursor:pointer;">
                                    <div class="d-flex justify-content-between align-items-center">
                                        <span class="fw-bold small">${GH.esc(d.diaSemana)}</span>
                                        <span class="small text-muted tabular-nums">${d.fecha.slice(5)}</span>
                                    </div>
                                    <div class="mt-2 small d-flex justify-content-between">
                                        <span class="text-muted">Plan:</span>
                                        <strong class="tabular-nums text-primary">${GH.fmtNum(d.horasPlanificadas, 1)}h</strong>
                                    </div>
                                    <div class="small d-flex justify-content-between">
                                        <span class="text-muted">Real:</span>
                                        <strong class="tabular-nums text-success">${GH.fmtNum(d.horasEjecutadas, 1)}h</strong>
                                    </div>
                                    <div class="gh-progress mt-2">
                                        <div class="gh-progress-bar ${d.porcentajeAvance >= 90 ? 'bg-danger' : 'bg-success'}" style="width:${Math.min(d.porcentajeAvance, 100)}%"></div>
                                    </div>
                                </div>
                            </div>
                        `).join('')}
                    </div>
                </div>

                <!-- Desglose por Actividad Madre -->
                <div class="gh-card p-3">
                    <h6 class="fw-bold mb-3"><i class="fa-solid fa-layer-group text-success me-2"></i>Desglose Plan vs Real por Actividad Madre</h6>
                    ${Object.keys(grupos).length ? Object.entries(grupos).sort().map(([g, list]) => {
                        const hp = list.reduce((s, p) => s + GH.getHorasPlan(p), 0);
                        const he = list.reduce((s, p) => s + Number(p.horasEjecutadas || 0), 0);
                        const pct = hp > 0 ? (he / hp * 100) : 0;
                        return `
                            <div class="border rounded-3 mb-3 overflow-hidden">
                                <div class="bg-light px-3 py-2 d-flex justify-content-between align-items-center border-bottom">
                                    <span class="fw-bold">${GH.esc(g)} <span class="badge bg-secondary-subtle text-dark ms-1">${list.length}</span></span>
                                    <div class="small tabular-nums">
                                        Plan: <strong class="text-primary">${GH.fmtNum(hp, 1)}h</strong> &bull;
                                        Real: <strong class="text-success">${GH.fmtNum(he, 1)}h</strong> &bull;
                                        <span class="badge ${pct >= 90 ? 'bg-danger' : pct >= 70 ? 'bg-warning text-dark' : 'bg-success'}">${GH.fmtNum(pct, 1)}%</span>
                                    </div>
                                </div>
                                <div class="table-responsive">
                                    <table class="table table-sm table-hover gh-table mb-0">
                                        <thead>
                                            <tr>
                                                <th>Cultivo</th>
                                                <th>Labor</th>
                                                <th>Bloque</th>
                                                <th class="text-end">Unid. Plan</th>
                                                <th class="text-end">Unid. Real</th>
                                                <th class="text-end">Hrs Plan</th>
                                                <th class="text-end">Hrs Real</th>
                                                <th class="text-end">Dif. Hrs</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            ${list.map((p) => {
                                                const hPlan = GH.getHorasPlan(p);
                                                const hEjec = Number(p.horasEjecutadas || 0);
                                                const dif = hPlan - hEjec;
                                                return `
                                                    <tr>
                                                        <td class="fw-semibold">${GH.esc(p.actividad?.producto?.nombre || 'General')}</td>
                                                        <td>${GH.esc(p.actividad?.nombre || '')}</td>
                                                        <td>${GH.esc(p.bloque || p.valvulas || '-')}</td>
                                                        <td class="text-end tabular-nums">${GH.fmtNum(p.unidadesPlanificadas, 1)}</td>
                                                        <td class="text-end tabular-nums">${GH.fmtNum(p.unidadesEjecutadas, 1)}</td>
                                                        <td class="text-end tabular-nums text-primary fw-semibold">${GH.fmtNum(hPlan, 2)}</td>
                                                        <td class="text-end tabular-nums text-success fw-semibold">${GH.fmtNum(hEjec, 2)}</td>
                                                        <td class="text-end tabular-nums fw-bold ${dif < 0 ? 'text-danger' : 'text-dark'}">${GH.fmtNum(dif, 2)}</td>
                                                    </tr>
                                                `;
                                            }).join('')}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        `;
                    }).join('') : '<div class="small text-muted text-center py-4">Sin actividades planificadas en esta semana.</div>'}
                </div>
            ` : `
                <!-- Vista Detalle Diario -->
                <div class="gh-card p-3">
                    <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
                        <h6 class="fw-bold mb-0"><i class="fa-solid fa-calendar-day text-primary me-2"></i>Detalle del Día: ${GH.esc(fechaDia)}</h6>
                        <input type="date" class="form-control form-control-sm" style="width:auto;" id="gh-comp-fecha-inp" value="${GH.esc(fechaDia)}">
                    </div>
                    ${(compDia?.items || []).length ? `
                        <div class="table-responsive">
                            <table class="table table-sm table-hover gh-table mb-0">
                                <thead>
                                    <tr>
                                        <th>Actividad</th>
                                        <th>Bloque</th>
                                        <th class="text-end">Horas Plan Día</th>
                                        <th class="text-end">Horas Ejecutadas</th>
                                        <th class="text-end">Diferencia</th>
                                        <th class="text-end">% Avance</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    ${compDia.items.map((it) => `
                                        <tr>
                                            <td class="fw-semibold">${GH.esc(it.actividad)}</td>
                                            <td>${GH.esc(it.bloque)}</td>
                                            <td class="text-end tabular-nums text-primary">${GH.fmtNum(it.horasPlanificadas, 2)} h</td>
                                            <td class="text-end tabular-nums text-success fw-bold">${GH.fmtNum(it.horasEjecutadas, 2)} h</td>
                                            <td class="text-end tabular-nums ${it.diferencia < 0 ? 'text-danger fw-bold' : ''}">${GH.fmtNum(it.diferencia, 2)} h</td>
                                            <td class="text-end tabular-nums">${GH.fmtNum(it.porcentajeAvance, 1)}%</td>
                                        </tr>
                                    `).join('')}
                                </tbody>
                                <tfoot class="table-light fw-bold">
                                    <tr>
                                        <td colspan="2">TOTAL DEL DÍA</td>
                                        <td class="text-end tabular-nums">${GH.fmtNum(compDia.totalPlanificado, 2)} h</td>
                                        <td class="text-end tabular-nums text-success">${GH.fmtNum(compDia.totalEjecutado, 2)} h</td>
                                        <td class="text-end tabular-nums">${GH.fmtNum(compDia.diferencia, 2)} h</td>
                                        <td class="text-end tabular-nums">${GH.fmtNum(compDia.porcentajeAvance, 1)}%</td>
                                    </tr>
                                </tfoot>
                            </table>
                        </div>
                    ` : '<div class="small text-muted text-center py-4">No hay plan diario ni ejecuciones registradas para esta fecha.</div>'}
                </div>
            `}
        `;

        document.getElementById('gh-comp-sem-sel')?.addEventListener('change', (e) => {
            semCodigo = e.target.value;
            window._ghCompSem = semCodigo;
            render();
        });
        document.getElementById('gh-tab-comp-sem')?.addEventListener('click', () => { vista = 'semana'; render(); });
        document.getElementById('gh-tab-comp-dia')?.addEventListener('click', () => { vista = 'dia'; render(); });
        document.getElementById('gh-comp-fecha-inp')?.addEventListener('change', (e) => {
            fechaDia = e.target.value;
            window._ghCompFecha = fechaDia;
            render();
        });
        root.querySelectorAll('.gh-comp-day-card').forEach((card) => {
            card.addEventListener('click', () => {
                fechaDia = card.dataset.fecha;
                window._ghCompFecha = fechaDia;
                vista = 'dia';
                render();
            });
        });
    }

    await render();
});
