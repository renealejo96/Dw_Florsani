/* Vista Rendimientos y Catálogos — Gestión de Horas (Florsani ERP) */
GH.registerView('rendimientos', async (root) => {
    let filtroGrupo = '';
    let filtroProducto = '';
    let filtroTexto = '';
    let subTab = 'rendimientos'; // rendimientos | productos

    let rendimientos = [];
    let productos = [];
    let unidades = [];

    function normTxt(s) {
        return String(s || '')
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .toUpperCase()
            .replace(/\s+/g, ' ')
            .trim();
    }

    function getFiltrados() {
        const q = normTxt(filtroTexto);
        return rendimientos.filter((r) => {
            if (filtroGrupo && normTxt(r.grupo) !== normTxt(filtroGrupo)) return false;
            if (filtroProducto && String(r.producto?.id || '') !== String(filtroProducto)) return false;
            if (q) {
                const hay = normTxt(`${r.grupo || ''} ${r.producto?.nombre || ''} ${r.producto?.codigo || ''} ${r.actividad?.nombre || ''} ${r.unidad?.nombre || ''}`);
                if (!hay.includes(q)) return false;
            }
            return true;
        });
    }

    function bindRowActions(tbody) {
        if (!tbody) return;
        tbody.querySelectorAll('.gh-r-upd').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const tr = btn.closest('tr');
                const val = parseFloat(tr.querySelector('.gh-r-val').value);
                if (!val || val <= 0) return GH.toast('Valor > 0 requerido', 'warning');
                await GH.api.updateRendimiento(Number(tr.dataset.rendId), { rendimiento: val });
                GH.toast('Rendimiento actualizado y propagado a semanas activas', 'success');
                await loadAndRender();
            });
        });
        tbody.querySelectorAll('.gh-r-del').forEach((btn) => {
            btn.addEventListener('click', async () => {
                if (!confirm('¿Desactivar este rendimiento?')) return;
                await GH.api.deleteRendimiento(Number(btn.closest('tr').dataset.rendId));
                GH.toast('Rendimiento desactivado', 'success');
                await loadAndRender();
            });
        });
    }

    function renderTablaRendimientos() {
        const tbody = document.getElementById('gh-rends-tbody');
        const cntBadge = document.getElementById('gh-rends-count-badge');
        if (!tbody) return;

        const filtrados = getFiltrados();
        if (cntBadge) cntBadge.textContent = `${filtrados.length} de ${rendimientos.length}`;

        if (!filtrados.length) {
            tbody.innerHTML = '<tr><td colspan="6" class="text-center text-muted py-4">No se encontraron rendimientos con esos filtros.</td></tr>';
            return;
        }

        tbody.innerHTML = filtrados.map((r) => {
            const esCosecha = normTxt(r.grupo).includes('COSECHA');
            const tpm = Number(r.producto?.tallosPorMalla || 25);
            const tallosH = esCosecha ? Number(r.rendimiento || 0) * tpm : 0;
            return `
                <tr data-rend-id="${r.id}">
                    <td><span class="badge bg-secondary-subtle text-dark fw-bold">${GH.esc(r.grupo || '-')}</span></td>
                    <td class="fw-bold">${GH.esc(r.producto?.nombre || '-')}</td>
                    <td>${GH.esc(r.actividad?.nombre || '-')}</td>
                    <td class="small text-muted">
                        ${GH.esc(r.unidad?.nombre || 'Camas/h')}
                        ${esCosecha ? `<div class="text-success fw-semibold" style="font-size:0.68rem;">${GH.fmtNum(tallosH, 0)} tallos/h (${tpm}/m)</div>` : ''}
                    </td>
                    <td>
                        <input type="number" step="any" class="form-control form-control-sm text-end tabular-nums gh-r-val" value="${r.rendimiento ?? 0}">
                    </td>
                    <td class="text-end">
                        <button class="btn btn-outline-primary btn-sm gh-r-upd" title="Actualizar y propagar"><i class="fa-solid fa-floppy-disk"></i></button>
                        <button class="btn btn-outline-danger btn-sm gh-r-del" title="Desactivar"><i class="fa-solid fa-trash"></i></button>
                    </td>
                </tr>
            `;
        }).join('');

        bindRowActions(tbody);
    }

    function updateGrupoChipsUI() {
        root.querySelectorAll('[data-rend-grupo-chip]').forEach((btn) => {
            const g = btn.dataset.rendGrupoChip || '';
            btn.classList.toggle('active', normTxt(g) === normTxt(filtroGrupo));
        });
    }

    function renderShell() {
        const gruposMap = new Map();
        rendimientos.forEach((r) => {
            const g = normTxt(r.grupo);
            if (!g) return;
            gruposMap.set(g, (gruposMap.get(g) || 0) + 1);
        });
        const gruposUnicos = Array.from(gruposMap.keys()).sort();

        root.innerHTML = `
            <div class="gh-card p-3 mb-3">
                <div class="d-flex flex-wrap justify-content-between align-items-center gap-2">
                    <div class="btn-group btn-group-sm">
                        <button class="btn ${subTab === 'rendimientos' ? 'btn-success' : 'btn-outline-secondary'}" id="gh-rtab-rends">
                            Rendimientos (${rendimientos.length})
                        </button>
                        <button class="btn ${subTab === 'productos' ? 'btn-success' : 'btn-outline-secondary'}" id="gh-rtab-prods">
                            Cultivos / Densidad (${productos.length})
                        </button>
                    </div>
                    <div class="d-flex flex-wrap gap-2">
                        <button class="btn btn-outline-primary btn-sm" id="gh-btn-imp-cons">
                            <i class="fa-solid fa-file-import me-1"></i>Importar cons_rendimientos.csv
                        </button>
                        <button class="btn btn-outline-success btn-sm fw-semibold" id="gh-btn-new-prod">
                            <i class="fa-solid fa-seedling me-1"></i>Nuevo Cultivo
                        </button>
                        <button class="btn btn-success btn-sm fw-semibold" id="gh-btn-new-rend">
                            <i class="fa-solid fa-plus me-1"></i>Nuevo Rendimiento
                        </button>
                    </div>
                </div>
            </div>

            ${subTab === 'rendimientos' ? `
                <div class="gh-card p-3">
                    <!-- Chips de Actividad Madre / Grupo -->
                    <div class="mb-2">
                        <div class="small fw-bold text-uppercase text-muted mb-1" style="font-size:0.70rem;">
                            <i class="fa-solid fa-layer-group me-1 text-success"></i>Actividad Madre / Grupo
                        </div>
                        <div class="d-flex flex-wrap gap-1" id="gh-r-grupo-chips">
                            <button type="button" class="gh-chip-btn ${!filtroGrupo ? 'active' : ''}" data-rend-grupo-chip="">
                                Todas (${rendimientos.length})
                            </button>
                            ${gruposUnicos.map((g) => `
                                <button type="button" class="gh-chip-btn ${normTxt(g) === normTxt(filtroGrupo) ? 'active' : ''}" data-rend-grupo-chip="${GH.esc(g)}">
                                    ${GH.esc(g)} <span class="opacity-75 ms-1">(${gruposMap.get(g)})</span>
                                </button>
                            `).join('')}
                        </div>
                    </div>

                    <!-- Barra de Filtros: Producto + Buscador libre sin pérdida de foco -->
                    <div class="d-flex flex-wrap align-items-center gap-2 mb-3 pt-2 border-top">
                        <select class="form-select form-select-sm fw-semibold" style="width:auto; min-width:170px;" id="gh-r-producto">
                            <option value="">Todos los Cultivos</option>
                            ${productos.map((p) => `<option value="${p.id}" ${String(p.id) === String(filtroProducto) ? 'selected' : ''}>${GH.esc(p.nombre)}</option>`).join('')}
                        </select>
                        <div class="input-group input-group-sm" style="max-width:290px;">
                            <span class="input-group-text bg-white"><i class="fa-solid fa-magnifying-glass text-muted"></i></span>
                            <input type="text" class="form-control" id="gh-r-search" autocomplete="off"
                                   placeholder="Buscar labor, cultivo o actividad..." value="${GH.esc(filtroTexto)}">
                        </div>
                        <button type="button" class="btn btn-outline-secondary btn-sm" id="gh-r-clear" title="Limpiar filtros">
                            <i class="fa-solid fa-broom me-1"></i>Limpiar
                        </button>
                        <span class="badge bg-light text-dark border ms-auto font-monospace" id="gh-rends-count-badge"></span>
                    </div>

                    <div class="table-responsive">
                        <table class="table table-sm table-hover gh-table mb-0">
                            <thead>
                                <tr>
                                    <th>Actividad Madre</th>
                                    <th>Cultivo</th>
                                    <th>Labor / Actividad</th>
                                    <th>Unidad</th>
                                    <th class="text-end" style="width:130px;">Rendimiento</th>
                                    <th class="text-end" style="width:120px;">Acciones</th>
                                </tr>
                            </thead>
                            <tbody id="gh-rends-tbody"></tbody>
                        </table>
                    </div>
                </div>
            ` : `
                <div class="gh-card p-3">
                    <div class="table-responsive">
                        <table class="table table-sm table-hover gh-table mb-0">
                            <thead>
                                <tr>
                                    <th>Código</th>
                                    <th>Cultivo</th>
                                    <th class="text-end" style="width:150px;">Densidad (pl/cama)</th>
                                    <th class="text-end" style="width:150px;">Tallos / Malla</th>
                                    <th class="text-end" style="width:100px;">Guardar</th>
                                </tr>
                            </thead>
                            <tbody>
                                ${productos.map((p) => `
                                    <tr data-prod-id="${p.id}">
                                        <td class="tabular-nums small text-muted">${GH.esc(p.codigo)}</td>
                                        <td class="fw-bold">${GH.esc(p.nombre)}</td>
                                        <td><input type="number" step="any" class="form-control form-control-sm text-end tabular-nums gh-p-dens" value="${p.densidad ?? ''}"></td>
                                        <td><input type="number" step="1" class="form-control form-control-sm text-end tabular-nums gh-p-tpm" value="${p.tallosPorMalla ?? 25}"></td>
                                        <td class="text-end">
                                            <button class="btn btn-outline-success btn-sm gh-p-save"><i class="fa-solid fa-floppy-disk"></i></button>
                                        </td>
                                    </tr>
                                `).join('')}
                            </tbody>
                        </table>
                    </div>
                </div>
            `}

            <!-- Modal Nuevo Cultivo -->
            <div class="modal fade" id="ghProdModal" tabindex="-1">
                <div class="modal-dialog modal-sm">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h6 class="modal-title fw-bold"><i class="fa-solid fa-seedling text-success me-2"></i>Nuevo Cultivo</h6>
                            <button type="button" class="btn-close" data-bs-dismiss="modal"></button>
                        </div>
                        <div class="modal-body">
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Nombre del Cultivo</label>
                                <input type="text" class="form-control form-control-sm" id="gh-np-nombre" list="gh-erp-cultivos-sug" placeholder="Ej: Eucalipto, Aster, Limonium">
                                <datalist id="gh-erp-cultivos-sug">
                                    <option value="Eucalipto"></option>
                                    <option value="Aster"></option>
                                    <option value="Limonium"></option>
                                    <option value="Achillea"></option>
                                    <option value="Craspedia"></option>
                                    <option value="Crysantemo"></option>
                                    <option value="Brillantina"></option>
                                    <option value="Sanguisorba"></option>
                                </datalist>
                            </div>
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Densidad (plantas / cama)</label>
                                <input type="number" step="any" min="0" class="form-control form-control-sm" id="gh-np-dens" placeholder="Ej: 250">
                                <div class="form-text" style="font-size:0.70rem;">Solo referencia técnica / conversión de plantas a camas; no altera el cálculo directo de horas.</div>
                            </div>
                            <div class="mb-0">
                                <label class="form-label small fw-bold">Tallos por Malla (Cosecha)</label>
                                <input type="number" step="1" min="1" class="form-control form-control-sm" id="gh-np-tpm" value="25">
                            </div>
                        </div>
                        <div class="modal-footer">
                            <button class="btn btn-secondary btn-sm" data-bs-dismiss="modal">Cancelar</button>
                            <button class="btn btn-success btn-sm fw-bold" id="gh-np-save">Guardar Cultivo</button>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Modal Nuevo Rendimiento -->
            <div class="modal fade" id="ghRendModal" tabindex="-1">
                <div class="modal-dialog">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h6 class="modal-title fw-bold"><i class="fa-solid fa-sliders text-success me-2"></i>Nuevo Estándar de Rendimiento</h6>
                            <button type="button" class="btn-close" data-bs-dismiss="modal"></button>
                        </div>
                        <div class="modal-body">
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Actividad Madre / Grupo</label>
                                <select class="form-select form-select-sm fw-semibold" id="gh-nr-grupo-sel">
                                    <option value="">Seleccione Actividad Madre...</option>
                                    ${gruposUnicos.map((g) => `<option value="${GH.esc(g)}" ${normTxt(g) === normTxt(filtroGrupo) ? 'selected' : ''}>${GH.esc(g)}</option>`).join('')}
                                    <option value="__NUEVA__">+ Crear nueva Actividad Madre...</option>
                                </select>
                                <input type="text" class="form-control form-control-sm mt-2 d-none text-uppercase" id="gh-nr-grupo-custom"
                                       placeholder="Ej: TUTORAJE, RIEGO (se guardará en MAYÚSCULAS sin tildes)">
                                <div class="form-text" style="font-size:0.70rem;">
                                    Usar el desplegable garantiza coincidencia exacta sin errores de tildes o minúsculas.
                                </div>
                            </div>
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Cultivo</label>
                                <select class="form-select form-select-sm" id="gh-nr-prod">
                                    ${productos.map((p) => `<option value="${p.id}" ${String(p.id) === String(filtroProducto) ? 'selected' : ''}>${GH.esc(p.nombre)}</option>`).join('')}
                                </select>
                            </div>
                            <div class="mb-2">
                                <label class="form-label small fw-bold">Nombre de la Labor</label>
                                <select class="form-select form-select-sm fw-semibold" id="gh-nr-labor-sel">
                                    <option value="">Seleccione Labor...</option>
                                </select>
                                <input type="text" class="form-control form-control-sm mt-2 d-none" id="gh-nr-labor-custom" placeholder="Ej: ARMADO DE CAMAS">
                                <div class="form-text" style="font-size:0.70rem;">
                                    Selecciona una labor oficial existente o crea una nueva para evitar duplicados (ej. "Cosechas" vs "Cosecha").
                                </div>
                            </div>
                            <div class="row g-2">
                                <div class="col-6">
                                    <label class="form-label small fw-bold">Unidad</label>
                                    <select class="form-select form-select-sm" id="gh-nr-unid">
                                        ${unidades.map((u) => `<option value="${u.id}">${GH.esc(u.nombre)}</option>`).join('')}
                                    </select>
                                </div>
                                <div class="col-6">
                                    <label class="form-label small fw-bold">Rendimiento (u/h)</label>
                                    <input type="number" step="any" min="0" class="form-control form-control-sm" id="gh-nr-val">
                                </div>
                            </div>
                        </div>
                        <div class="modal-footer">
                            <button class="btn btn-secondary btn-sm" data-bs-dismiss="modal">Cancelar</button>
                            <button class="btn btn-success btn-sm fw-bold" id="gh-nr-save">Guardar</button>
                        </div>
                    </div>
                </div>
            </div>
        `;

        // Tabs
        document.getElementById('gh-rtab-rends')?.addEventListener('click', () => { subTab = 'rendimientos'; renderShell(); });
        document.getElementById('gh-rtab-prods')?.addEventListener('click', () => { subTab = 'productos'; renderShell(); });

        // Filtros en vivo (solo redibujan tbody, sin recargar ni perder el foco del buscador)
        root.querySelectorAll('[data-rend-grupo-chip]').forEach((btn) => {
            btn.addEventListener('click', () => {
                filtroGrupo = btn.dataset.rendGrupoChip || '';
                updateGrupoChipsUI();
                renderTablaRendimientos();
            });
        });
        document.getElementById('gh-r-producto')?.addEventListener('change', (e) => {
            filtroProducto = e.target.value;
            renderTablaRendimientos();
        });
        document.getElementById('gh-r-search')?.addEventListener('input', (e) => {
            filtroTexto = e.target.value;
            renderTablaRendimientos();
        });
        document.getElementById('gh-r-clear')?.addEventListener('click', () => {
            filtroGrupo = '';
            filtroProducto = '';
            filtroTexto = '';
            const selP = document.getElementById('gh-r-producto');
            const inpS = document.getElementById('gh-r-search');
            if (selP) selP.value = '';
            if (inpS) inpS.value = '';
            updateGrupoChipsUI();
            renderTablaRendimientos();
        });

        // Importar CSV
        document.getElementById('gh-btn-imp-cons')?.addEventListener('click', async () => {
            const res = await GH.api.importarRendimientosGrupos();
            GH.toast(`Importados: ${res.rendimientosImportados} nuevos, ${res.rendimientosActualizados} actualizados`, 'success');
            await loadAndRender();
        });

        // Guardar parámetros de cultivos
        root.querySelectorAll('.gh-p-save').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const tr = btn.closest('tr');
                await GH.api.updateProducto(Number(tr.dataset.prodId), {
                    densidad: tr.querySelector('.gh-p-dens').value,
                    tallosPorMalla: tr.querySelector('.gh-p-tpm').value,
                });
                GH.toast('Parámetros del cultivo guardados', 'success');
                await loadAndRender();
            });
        });

        // Modal Nuevo Cultivo
        const prodModalEl = document.getElementById('ghProdModal');
        const prodModal = prodModalEl ? new bootstrap.Modal(prodModalEl) : null;
        document.getElementById('gh-btn-new-prod')?.addEventListener('click', () => {
            const inpN = document.getElementById('gh-np-nombre');
            if (inpN) inpN.value = '';
            prodModal?.show();
            setTimeout(() => inpN?.focus(), 180);
        });
        document.getElementById('gh-np-save')?.addEventListener('click', async () => {
            const nombre = (document.getElementById('gh-np-nombre')?.value || '').trim();
            const densidad = document.getElementById('gh-np-dens')?.value;
            const tallosPorMalla = document.getElementById('gh-np-tpm')?.value || 25;
            if (!nombre) return GH.toast('Ingresa el nombre del cultivo', 'warning');
            try {
                await GH.api.createProducto({
                    nombre,
                    codigo: normTxt(nombre).replace(/\s+/g, '_'),
                    densidad: densidad !== '' ? parseFloat(densidad) : null,
                    tallosPorMalla: parseInt(tallosPorMalla, 10) || 25,
                });
                prodModal?.hide();
                GH.toast(`Cultivo "${nombre}" creado`, 'success');
                await loadAndRender();
            } catch (ex) {
                GH.toast(ex.message || 'Error creando cultivo', 'error');
            }
        });

        // Modal Nuevo Rendimiento con desplegable de Actividad Madre y de Labor
        const modalEl = document.getElementById('ghRendModal');
        const rendModal = modalEl ? new bootstrap.Modal(modalEl) : null;
        const selGrupo = document.getElementById('gh-nr-grupo-sel');
        const inpGrupoCustom = document.getElementById('gh-nr-grupo-custom');
        const selLabor = document.getElementById('gh-nr-labor-sel');
        const inpLaborCustom = document.getElementById('gh-nr-labor-custom');

        function populateLaboresDropdown(grupoSeleccionado) {
            if (!selLabor) return;
            const gNorm = normTxt(grupoSeleccionado);
            const pool = (gNorm && gNorm !== '__NUEVA__')
                ? rendimientos.filter((r) => normTxt(r.grupo) === gNorm)
                : rendimientos;
            const seen = new Map();
            pool.forEach((r) => {
                const nom = (r.actividad?.nombre || '').trim();
                const k = normTxt(nom);
                if (nom && !seen.has(k)) seen.set(k, nom);
            });
            const labores = Array.from(seen.values()).sort((a, b) => a.localeCompare(b));
            const prevVal = selLabor.value;
            selLabor.innerHTML = `<option value="">Seleccione Labor...</option>` +
                labores.map((l) => `<option value="${GH.esc(l)}">${GH.esc(l)}</option>`).join('') +
                `<option value="__NUEVA__">+ Crear nueva labor...</option>`;
            if (prevVal && (labores.includes(prevVal) || prevVal === '__NUEVA__')) {
                selLabor.value = prevVal;
            }
            const esNuevaLab = selLabor.value === '__NUEVA__';
            inpLaborCustom?.classList.toggle('d-none', !esNuevaLab);
        }

        selGrupo?.addEventListener('change', () => {
            const esNueva = selGrupo.value === '__NUEVA__';
            inpGrupoCustom?.classList.toggle('d-none', !esNueva);
            if (esNueva) inpGrupoCustom?.focus();
            populateLaboresDropdown(selGrupo.value);
        });

        selLabor?.addEventListener('change', () => {
            const esNueva = selLabor.value === '__NUEVA__';
            inpLaborCustom?.classList.toggle('d-none', !esNueva);
            if (esNueva) inpLaborCustom?.focus();
        });

        document.getElementById('gh-btn-new-rend')?.addEventListener('click', () => {
            if (selGrupo && filtroGrupo) {
                selGrupo.value = normTxt(filtroGrupo);
                inpGrupoCustom?.classList.add('d-none');
            }
            populateLaboresDropdown(selGrupo ? selGrupo.value : '');
            rendModal?.show();
        });

        document.getElementById('gh-nr-save')?.addEventListener('click', async () => {
            const rawSel = selGrupo ? selGrupo.value : '';
            const grupo = rawSel === '__NUEVA__'
                ? normTxt(inpGrupoCustom?.value || '')
                : normTxt(rawSel);
            const productoId = Number(document.getElementById('gh-nr-prod').value);
            const rawLab = selLabor ? selLabor.value : '';
            const nombreLabor = (rawLab === '__NUEVA__' ? (inpLaborCustom?.value || '') : rawLab).trim();
            const unidadId = Number(document.getElementById('gh-nr-unid').value);
            const rendimiento = parseFloat(document.getElementById('gh-nr-val').value);
            if (!grupo || !nombreLabor || !rendimiento || rendimiento <= 0) {
                return GH.toast('Selecciona Actividad Madre, Labor y un rendimiento > 0', 'warning');
            }
            await GH.api.createRendimiento({ grupo, productoId, nombreLabor, unidadId, rendimiento });
            rendModal?.hide();
            GH.toast(`Rendimiento creado en ${grupo} (${nombreLabor})`, 'success');
            await loadAndRender();
        });

        if (subTab === 'rendimientos') {
            renderTablaRendimientos();
        }
    }

    async function loadAndRender() {
        const [rList, pList, uList] = await Promise.all([
            GH.api.getRendimientos().catch(() => []),
            GH.api.getProductos().catch(() => []),
            GH.api.getUnidades().catch(() => []),
        ]);
        rendimientos = rList;
        productos = pList;
        unidades = uList;
        renderShell();
    }

    await loadAndRender();
});
