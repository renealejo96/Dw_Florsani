/* Vista Personal — Gestión de Horas (Florsani ERP) */
GH.registerView('personal', async (root) => {
    let filtroArea = '';
    let filtroTexto = '';

    async function render() {
        const [trabajadores, areas] = await Promise.all([
            GH.api.getTrabajadores().catch(() => []),
            GH.api.getAreas().catch(() => []),
        ]);

        const activos = trabajadores.filter((t) => t.activo).length;
        const inactivos = trabajadores.length - activos;

        const filtrados = trabajadores.filter((t) => {
            if (filtroArea && String(t.areaId || '') !== filtroArea) return false;
            if (filtroTexto) {
                const q = filtroTexto.toLowerCase();
                const hay = `${t.cedula || ''} ${t.nombre || ''} ${t.cargo || ''}`.toLowerCase();
                if (!hay.includes(q)) return false;
            }
            return true;
        });

        root.innerHTML = `
            <div class="row g-3 mb-3">
                <div class="col-6 col-md-4">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl">Trabajadores Activos</div>
                        <div class="gh-kpi-val text-success">${activos}</div>
                    </div>
                </div>
                <div class="col-6 col-md-4">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl">Inactivos</div>
                        <div class="gh-kpi-val text-muted">${inactivos}</div>
                    </div>
                </div>
                <div class="col-12 col-md-4">
                    <div class="gh-kpi">
                        <div class="gh-kpi-lbl">Horas Nómina Ideal (40h)</div>
                        <div class="gh-kpi-val text-primary">${GH.fmtNum(activos * 40, 0)} h</div>
                    </div>
                </div>
            </div>

            <div class="gh-card p-3">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
                    <div class="d-flex flex-wrap gap-2">
                        <input type="text" class="form-control form-control-sm" style="width:220px;" id="gh-per-search"
                               placeholder="Buscar cédula, nombre o cargo..." value="${GH.esc(filtroTexto)}">
                        <select class="form-select form-select-sm" style="width:auto;" id="gh-per-area">
                            <option value="">Todas las Áreas</option>
                            ${areas.map((a) => `<option value="${a.id}" ${String(a.id) === filtroArea ? 'selected' : ''}>${GH.esc(a.nombre)}</option>`).join('')}
                        </select>
                    </div>
                    <div class="d-flex gap-2">
                        <button class="btn btn-outline-primary btn-sm" id="gh-btn-imp-personal">
                            <i class="fa-solid fa-file-csv me-1"></i>Importar personal.csv
                        </button>
                        <button class="btn btn-success btn-sm fw-semibold" id="gh-btn-new-trab">
                            <i class="fa-solid fa-user-plus me-1"></i>Nuevo Trabajador
                        </button>
                    </div>
                </div>

                <div class="table-responsive">
                    <table class="table table-sm table-hover gh-table mb-0">
                        <thead>
                            <tr>
                                <th>Cédula</th>
                                <th>Nombre</th>
                                <th>Cargo</th>
                                <th>Área</th>
                                <th>Estado</th>
                                <th class="text-end">Acción</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${filtrados.length ? filtrados.map((t) => `
                                <tr class="${t.activo ? '' : 'opacity-50'}">
                                    <td class="tabular-nums fw-semibold">${GH.esc(t.cedula)}</td>
                                    <td class="fw-bold">${GH.esc(t.nombre)}</td>
                                    <td class="small">${GH.esc(t.cargo || '-')}</td>
                                    <td><span class="badge bg-light text-dark border">${GH.esc(t.area?.nombre || 'Sin área')}</span></td>
                                    <td>
                                        <span class="badge ${t.activo ? 'bg-success-subtle text-success' : 'bg-secondary-subtle text-secondary'}">
                                            ${t.activo ? 'Activo' : 'Inactivo'}
                                        </span>
                                    </td>
                                    <td class="text-end">
                                        <button class="btn btn-sm ${t.activo ? 'btn-outline-danger' : 'btn-outline-success'} gh-btn-toggle-trab" data-id="${t.id}">
                                            ${t.activo ? 'Desactivar' : 'Activar'}
                                        </button>
                                    </td>
                                </tr>
                            `).join('') : '<tr><td colspan="6" class="text-center text-muted py-4">Sin trabajadores que coincidan.</td></tr>'}
                        </tbody>
                    </table>
                </div>
            </div>

            <!-- Modal Nuevo Trabajador -->
            <div class="modal fade" id="ghTrabModal" tabindex="-1">
                <div class="modal-dialog">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h6 class="modal-title fw-bold"><i class="fa-solid fa-user-plus text-success me-2"></i>Nuevo Trabajador</h6>
                            <button type="button" class="btn-close" data-bs-dismiss="modal"></button>
                        </div>
                        <div class="modal-body">
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Cédula</label>
                                <input type="text" class="form-control form-control-sm" id="gh-tr-cedula">
                            </div>
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Nombre Completo</label>
                                <input type="text" class="form-control form-control-sm" id="gh-tr-nombre">
                            </div>
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Cargo</label>
                                <input type="text" class="form-control form-control-sm" id="gh-tr-cargo" placeholder="Ej: PY_COSECHA">
                            </div>
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Área</label>
                                <select class="form-select form-select-sm" id="gh-tr-area">
                                    <option value="">Sin área</option>
                                    ${areas.map((a) => `<option value="${a.id}">${GH.esc(a.nombre)}</option>`).join('')}
                                </select>
                            </div>
                        </div>
                        <div class="modal-footer">
                            <button class="btn btn-secondary btn-sm" data-bs-dismiss="modal">Cancelar</button>
                            <button class="btn btn-success btn-sm fw-bold" id="gh-tr-save">Guardar</button>
                        </div>
                    </div>
                </div>
            </div>
        `;

        document.getElementById('gh-per-search')?.addEventListener('input', (e) => {
            filtroTexto = e.target.value;
            render();
        });
        document.getElementById('gh-per-area')?.addEventListener('change', (e) => {
            filtroArea = e.target.value;
            render();
        });
        document.getElementById('gh-btn-imp-personal')?.addEventListener('click', async () => {
            const res = await GH.api.importarPersonalCsv();
            GH.toast(`Importados: ${res.creados} nuevos, ${res.actualizados} actualizados`, 'success');
            render();
        });
        root.querySelectorAll('.gh-btn-toggle-trab').forEach((btn) => {
            btn.addEventListener('click', async () => {
                await GH.api.toggleTrabajador(Number(btn.dataset.id));
                GH.toast('Estado actualizado', 'success');
                render();
            });
        });

        const modalEl = document.getElementById('ghTrabModal');
        const trabModal = modalEl ? new bootstrap.Modal(modalEl) : null;
        document.getElementById('gh-btn-new-trab')?.addEventListener('click', () => trabModal?.show());
        document.getElementById('gh-tr-save')?.addEventListener('click', async () => {
            const cedula = document.getElementById('gh-tr-cedula').value.trim();
            const nombre = document.getElementById('gh-tr-nombre').value.trim();
            const cargo = document.getElementById('gh-tr-cargo').value.trim();
            const areaId = document.getElementById('gh-tr-area').value || null;
            if (!cedula || !nombre) return GH.toast('Cédula y nombre son obligatorios', 'warning');
            await GH.api.createTrabajador({ cedula, nombre, cargo, areaId });
            trabModal?.hide();
            GH.toast('Trabajador creado', 'success');
            render();
        });
    }

    await render();
});
