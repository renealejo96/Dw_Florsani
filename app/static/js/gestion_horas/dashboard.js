/* Vista Dashboard — Gestión de Horas (Florsani ERP) */
GH.registerView('dashboard', async (root) => {
    const [stats, semanasDisp, semActual, semSiguiente, grupos] = await Promise.all([
        GH.api.getDashboard().catch(() => ({})),
        GH.api.getSemanasDisponibles().catch(() => []),
        GH.api.getSemanaActual().catch(() => null),
        GH.api.getSemanaSiguiente().catch(() => null),
        GH.api.getGrupos().catch(() => []),
    ]);

    const todasSemanas = await GH.api.getSemanas().catch(() => semanasDisp);
    let semanaSelCodigo = window._ghDashSemana || semActual?.codigoAass || semanasDisp[0]?.codigoAass || '';
    let filtroGrupoHist = window._ghDashGrupoHist || 'TODOS';

    async function render() {
        const semObj = todasSemanas.find((s) => s.codigoAass === semanaSelCodigo) || semActual;
        const [planActual, ejecActual, planSig] = await Promise.all([
            semObj ? GH.api.getPlanificacionSemana(semObj.codigoAass).catch(() => []) : [],
            semObj ? GH.api.getEjecucionesSemana(semObj.codigoAass).catch(() => []) : [],
            semSiguiente ? GH.api.getPlanificacionSemana(semSiguiente.codigoAass).catch(() => []) : [],
        ]);

        // Desglose por labor madre
        const planPorGrupo = {};
        const ejecPorGrupo = {};
        let totalPlan = 0;
        let totalEjec = 0;

        planActual.forEach((p) => {
            const g = GH.getGrupoPlan(p);
            const h = GH.getHorasPlan(p);
            planPorGrupo[g] = (planPorGrupo[g] || 0) + h;
            totalPlan += h;
        });

        ejecActual.forEach((e) => {
            const raw = (e.actividad?.laborMadre || e.planificacion?.actividad?.laborMadre || 'GENERAL').toUpperCase();
            const g = raw.includes('COSECHA') ? 'COSECHA' : raw;
            const h = Number(e.horasReales || 0);
            ejecPorGrupo[g] = (ejecPorGrupo[g] || 0) + h;
            totalEjec += h;
        });

        const pct = totalPlan > 0 ? Math.min((totalEjec / totalPlan) * 100, 150) : 0;
        const pctGauge = Math.min(pct, 100);
        const angle = (pctGauge * 1.8) - 90;
        const pctColor = pct < 30 ? '#dc2626' : pct < 60 ? '#d97706' : pct < 90 ? '#2563eb' : '#059669';
        const pendientes = Math.max(totalPlan - totalEjec, 0);

        const gruposUnicos = Array.from(new Set([...Object.keys(planPorGrupo), ...Object.keys(ejecPorGrupo)])).sort();

        // Próxima semana
        const planSigGrupo = {};
        let totalPlanSig = 0;
        planSig.forEach((p) => {
            const g = GH.getGrupoPlan(p);
            const h = GH.getHorasPlan(p);
            planSigGrupo[g] = (planSigGrupo[g] || 0) + h;
            totalPlanSig += h;
        });

        // Historial últimas 6 semanas con estado distinto de FUTURA
        const histSems = todasSemanas
            .filter((s) => s.estado !== 'FUTURA')
            .slice(0, 6)
            .reverse();

        const histData = await Promise.all(
            histSems.map(async (s) => {
                const [pl, ej] = await Promise.all([
                    GH.api.getPlanificacionSemana(s.codigoAass).catch(() => []),
                    GH.api.getEjecucionesSemana(s.codigoAass).catch(() => []),
                ]);
                let hp = 0;
                let he = 0;
                pl.forEach((p) => {
                    const g = GH.getGrupoPlan(p);
                    if (filtroGrupoHist === 'TODOS' || g === filtroGrupoHist) hp += GH.getHorasPlan(p);
                });
                ej.forEach((e) => {
                    const raw = (e.actividad?.laborMadre || e.planificacion?.actividad?.laborMadre || 'GENERAL').toUpperCase();
                    const g = raw.includes('COSECHA') ? 'COSECHA' : raw;
                    if (filtroGrupoHist === 'TODOS' || g === filtroGrupoHist) he += Number(e.horasReales || 0);
                });
                return { codigo: s.codigoAass, plan: hp, ejec: he, margen: he - hp };
            })
        );

        const maxHist = Math.max(10, ...histData.map((d) => Math.max(d.plan, d.ejec)));
        const personalPorArea = stats.personalPorArea || [];
        const horasNomina = personalPorArea.reduce((acc, a) => acc + (a.cantidad || 0) * 40, 0);

        root.innerHTML = `
            <!-- Fila 1: KPIs principales -->
            <div class="row g-3 mb-3">
                <div class="col-6 col-md-3 col-xl">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl"><i class="fa-solid fa-users text-success me-1"></i>Personal Activo</div>
                        <div class="gh-kpi-val">${stats.totalTrabajadores || 0}</div>
                        <div class="small text-muted">${stats.totalAreas || 0} áreas activas</div>
                    </div>
                </div>
                <div class="col-6 col-md-3 col-xl">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl"><i class="fa-solid fa-business-time text-primary me-1"></i>Horas Nómina (40h)</div>
                        <div class="gh-kpi-val text-primary">${GH.fmtNum(horasNomina, 0)} h</div>
                        <div class="small text-muted">Capacidad ideal semanal</div>
                    </div>
                </div>
                <div class="col-6 col-md-3 col-xl">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl"><i class="fa-solid fa-calendar-check text-info me-1"></i>Planificado Sem. ${GH.esc(semObj?.codigoAass || '--')}</div>
                        <div class="gh-kpi-val">${GH.fmtNum(totalPlan, 1)} h</div>
                        <div class="small text-muted">${planActual.length} actividades</div>
                    </div>
                </div>
                <div class="col-6 col-md-3 col-xl">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl"><i class="fa-solid fa-clipboard-check text-success me-1"></i>Ejecutado Real</div>
                        <div class="gh-kpi-val text-success">${GH.fmtNum(totalEjec, 1)} h</div>
                        <div class="small text-muted">Pendiente: ${GH.fmtNum(pendientes, 1)} h</div>
                    </div>
                </div>
                <div class="col-12 col-md-12 col-xl">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl"><i class="fa-solid fa-sliders text-warning me-1"></i>Catálogo Activo</div>
                        <div class="gh-kpi-val">${stats.totalRendimientos || 0}</div>
                        <div class="small text-muted">${stats.totalProductos || 0} cultivos &bull; ${stats.totalActividades || 0} labores</div>
                    </div>
                </div>
            </div>

            <!-- Fila 2: Velocímetro de avance + Selector de semana -->
            <div class="gh-card p-3 mb-3">
                <div class="d-flex flex-wrap align-items-center justify-content-between gap-2 mb-3">
                    <div>
                        <h6 class="fw-bold mb-0"><i class="fa-solid fa-gauge-high text-success me-2"></i>Avance de Horas Semanal</h6>
                        <div class="small text-muted">${semObj ? `${semObj.fechaInicio} al ${semObj.fechaFin}` : 'Sin semana'}</div>
                    </div>
                    <div class="d-flex align-items-center gap-2">
                        <label class="small fw-semibold text-muted mb-0">Semana:</label>
                        <select class="form-select form-select-sm" style="width:auto;" id="gh-dash-sem-select">
                            ${todasSemanas.filter((s) => s.estado !== 'FUTURA').map((s) => `
                                <option value="${GH.esc(s.codigoAass)}" ${s.codigoAass === semObj?.codigoAass ? 'selected' : ''}>
                                    Sem ${GH.esc(s.codigoAass)} (${GH.esc(s.estado)})
                                </option>
                            `).join('')}
                        </select>
                    </div>
                </div>

                <div class="row align-items-center g-3">
                    <!-- Planificado por labor -->
                    <div class="col-md-4">
                        <div class="p-3 rounded-3 bg-light border">
                            <div class="small text-uppercase fw-bold text-primary mb-2">Planificado (${GH.fmtNum(totalPlan, 1)} h)</div>
                            ${gruposUnicos.length ? gruposUnicos.map((g) => `
                                <div class="d-flex justify-content-between small py-1 border-bottom">
                                    <span class="fw-semibold text-dark">${GH.esc(g)}</span>
                                    <span class="tabular-nums fw-bold text-primary">${GH.fmtNum(planPorGrupo[g] || 0, 1)} h</span>
                                </div>
                            `).join('') : '<div class="small text-muted">Sin actividades planificadas aún</div>'}
                        </div>
                    </div>

                    <!-- Gauge SVG -->
                    <div class="col-md-4 text-center">
                        <svg viewBox="0 0 220 135" style="max-width:240px;width:100%;">
                            <defs>
                                <linearGradient id="ghGaugeGrad" x1="0%" y1="0%" x2="100%" y2="0%">
                                    <stop offset="0%" stop-color="#dc2626"/>
                                    <stop offset="45%" stop-color="#f59e0b"/>
                                    <stop offset="100%" stop-color="#059669"/>
                                </linearGradient>
                            </defs>
                            <path d="M 20 115 A 90 90 0 0 1 200 115" fill="none" stroke="#e2e8f0" stroke-width="18" stroke-linecap="round"/>
                            <path d="M 20 115 A 90 90 0 0 1 200 115" fill="none" stroke="url(#ghGaugeGrad)" stroke-width="18" stroke-linecap="round"
                                  stroke-dasharray="${(pctGauge / 100) * 283} 283"/>
                            <g transform="translate(110,115) rotate(${angle})">
                                <line x1="0" y1="0" x2="0" y2="-74" stroke="#0f172a" stroke-width="3.5" stroke-linecap="round"/>
                                <circle cx="0" cy="0" r="6" fill="#0f172a"/>
                            </g>
                        </svg>
                        <div class="fs-2 fw-bold tabular-nums" style="color:${pctColor};margin-top:-12px;">${GH.fmtNum(pct, 1)}%</div>
                        <div class="small text-muted">Faltan <strong class="tabular-nums">${GH.fmtNum(pendientes, 1)} h</strong> para completar el plan</div>
                    </div>

                    <!-- Ejecutado por labor -->
                    <div class="col-md-4">
                        <div class="p-3 rounded-3 bg-light border">
                            <div class="small text-uppercase fw-bold text-success mb-2">Ejecutado (${GH.fmtNum(totalEjec, 1)} h)</div>
                            ${gruposUnicos.length ? gruposUnicos.map((g) => `
                                <div class="d-flex justify-content-between small py-1 border-bottom">
                                    <span class="fw-semibold text-dark">${GH.esc(g)}</span>
                                    <span class="tabular-nums fw-bold text-success">${GH.fmtNum(ejecPorGrupo[g] || 0, 1)} h</span>
                                </div>
                            `).join('') : '<div class="small text-muted">Sin ejecuciones registradas</div>'}
                        </div>
                    </div>
                </div>
            </div>

            <!-- Fila 3: Historial últimas 6 semanas + Próxima Semana y Personal por Área -->
            <div class="row g-3">
                <div class="col-lg-7">
                    <div class="gh-card p-3 h-100">
                        <div class="d-flex flex-wrap align-items-center justify-content-between gap-2 mb-3">
                            <h6 class="fw-bold mb-0"><i class="fa-solid fa-chart-column text-primary me-2"></i>Historial Semanal (Plan vs Real)</h6>
                            <select class="form-select form-select-sm" style="width:auto;" id="gh-dash-grupo-hist">
                                <option value="TODOS" ${filtroGrupoHist === 'TODOS' ? 'selected' : ''}>Todas las Labores</option>
                                ${grupos.map((g) => `<option value="${GH.esc(g)}" ${filtroGrupoHist === g ? 'selected' : ''}>${GH.esc(g)}</option>`).join('')}
                            </select>
                        </div>
                        ${histData.length ? `
                            <div class="d-flex align-items-end justify-content-around gap-2 pt-3" style="height:210px;">
                                ${histData.map((d) => {
                                    const hpPct = Math.max(4, Math.round((d.plan / maxHist) * 140));
                                    const hePct = Math.max(4, Math.round((d.ejec / maxHist) * 140));
                                    const marginClass = d.margen >= 0 ? 'bg-success-subtle text-success' : 'bg-danger-subtle text-danger';
                                    return `
                                        <div class="text-center flex-fill">
                                            <span class="badge ${marginClass} mb-1 tabular-nums" style="font-size:0.68rem;">${d.margen >= 0 ? '+' : ''}${GH.fmtNum(d.margen, 1)}h</span>
                                            <div class="d-flex align-items-end justify-content-center gap-1" style="height:145px;">
                                                <div title="Plan: ${GH.fmtNum(d.plan, 1)}h" style="width:20px;height:${hpPct}px;background:#2563eb;border-radius:4px 4px 0 0;"></div>
                                                <div title="Real: ${GH.fmtNum(d.ejec, 1)}h" style="width:20px;height:${hePct}px;background:#059669;border-radius:4px 4px 0 0;"></div>
                                            </div>
                                            <div class="small fw-bold tabular-nums mt-1">${GH.esc(d.codigo)}</div>
                                        </div>
                                    `;
                                }).join('')}
                            </div>
                            <div class="d-flex justify-content-center gap-3 mt-2 small text-muted">
                                <span><span class="d-inline-block rounded-1 me-1" style="width:12px;height:12px;background:#2563eb;"></span>Planificado</span>
                                <span><span class="d-inline-block rounded-1 me-1" style="width:12px;height:12px;background:#059669;"></span>Ejecutado</span>
                            </div>
                        ` : '<div class="text-center text-muted py-5 small">Sin historial suficiente todavía</div>'}
                    </div>
                </div>

                <div class="col-lg-5">
                    <div class="gh-card p-3 mb-3">
                        <div class="d-flex justify-content-between align-items-center mb-2">
                            <h6 class="fw-bold mb-0"><i class="fa-solid fa-calendar-plus text-warning me-2"></i>Próxima Semana: ${GH.esc(semSiguiente?.codigoAass || '--')}</h6>
                            <span class="badge bg-warning-subtle text-warning-emphasis">${GH.esc(semSiguiente?.estado || 'N/A')}</span>
                        </div>
                        <div class="small text-muted mb-2">${semSiguiente ? `${semSiguiente.fechaInicio} al ${semSiguiente.fechaFin}` : ''}</div>
                        ${Object.keys(planSigGrupo).length ? Object.entries(planSigGrupo).map(([g, h]) => `
                            <div class="d-flex justify-content-between small py-1 border-bottom">
                                <span>${GH.esc(g)}</span>
                                <strong class="tabular-nums">${GH.fmtNum(h, 1)} h</strong>
                            </div>
                        `).join('') + `<div class="d-flex justify-content-between small fw-bold pt-2"><span>Total Próxima Semana</span><span class="tabular-nums text-success">${GH.fmtNum(totalPlanSig, 1)} h</span></div>`
                        : '<div class="small text-muted">Aún sin actividades planificadas para la próxima semana.</div>'}
                    </div>

                    <div class="gh-card p-3">
                        <h6 class="fw-bold mb-2"><i class="fa-solid fa-people-group text-success me-2"></i>Personal Activo por Área</h6>
                        ${personalPorArea.filter((a) => a.cantidad > 0).length ? personalPorArea.filter((a) => a.cantidad > 0).map((a) => `
                            <div class="d-flex justify-content-between align-items-center small py-1 border-bottom">
                                <span class="fw-semibold">${GH.esc(a.area)}</span>
                                <span class="badge bg-success-subtle text-success tabular-nums">${a.cantidad} pers. &bull; ${a.cantidad * 40}h</span>
                            </div>
                        `).join('') : '<div class="small text-muted">No hay personal cargado aún.</div>'}
                    </div>
                </div>
            </div>
        `;

        document.getElementById('gh-dash-sem-select')?.addEventListener('change', (e) => {
            semanaSelCodigo = e.target.value;
            window._ghDashSemana = semanaSelCodigo;
            render();
        });
        document.getElementById('gh-dash-grupo-hist')?.addEventListener('change', (e) => {
            filtroGrupoHist = e.target.value;
            window._ghDashGrupoHist = filtroGrupoHist;
            render();
        });
    }

    await render();
});
