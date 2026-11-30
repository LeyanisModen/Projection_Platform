import { Component, OnInit, ChangeDetectorRef, HostListener } from '@angular/core';
import { ElementRef, ViewChild } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterModule } from '@angular/router';
import {
    CdkDragDrop,
    DragDropModule,
    moveItemInArray,
    transferArrayItem,
} from '@angular/cdk/drag-drop';
import {
    ApiService, Proyecto, Modulo, User, FotoFabricacion, Imagen,
    DetalleModuloFase, TechnicalImportStats, GrupoBastidor, GrupoBastidorModulo,
    EstrategiaBastidor, ModuloFase, Edificio, PlantaTipo, IncidenciaOrden, HojaIncidencias
} from '../../../services/api.service';
import { switchMap, forkJoin, of, Observable } from 'rxjs';
import { environment } from '../../../../environments/environment';
import { ProjectControlsComponent } from './project-controls.component';
import { RackViewOrder, rackInsertionIndex } from './rack-order.utils';
import { ZoomableImageComponent } from '../../../shared/zoomable-image/zoomable-image.component';
import {
    appendModuleImportCandidate,
    MODULE_IMPORT_MAX_UPLOAD_BYTES,
    ModuleImportCandidate,
    scanModuleImportFolder,
} from './module-import.utils';
import { getModuloPhaseAction } from './phase-action.utils';
import { HojasIncidenciasComponent } from '../../../shared/hojas-incidencias.component';
import { CamionesProyectoComponent } from '../../../shared/camiones-proyecto.component';
import { enPruebas, nombreDescarga } from '../../../shared/en-pruebas';

/** Ficheros del proyecto que la oficina sube desde "Archivos". El plano ya no se
 *  sube: se generara a partir de la base de datos del proyecto. Los elementos
 *  sueltos tampoco: vienen en la pestaña ELEMENTOS SUELTOS del despiece. Las
 *  etiquetas y el resumen de kilos, a prueba (solo staging y local). */
type ProjectFileType = 'despiece' | 'etiquetas' | 'resumen_kilos';

const PROJECT_FILE_FIELDS = {
    despiece: 'despiece_archivo',
    etiquetas: 'etiquetas_archivo',
    resumen_kilos: 'resumen_kilos_archivo',
} as const satisfies Record<ProjectFileType, keyof Proyecto>;

/** Los que tienen que ser un Excel, con lo que se dice si no lo es. */
const PROJECT_FILE_EXCEL: Partial<Record<ProjectFileType, string>> = {
    despiece: 'El despiece debe ser un Excel (.xlsx).',
    resumen_kilos: 'El resumen de kilos debe ser un Excel (.xlsx).',
};

const EXCEL_EXTENSIONS = ['.xlsx', '.xlsm', '.xls'];

function prefijoComun(a: string, b: string): number {
    let i = 0;
    while (i < a.length && i < b.length && a[i] === b[i]) i++;
    return i;
}

@Component({
    selector: 'app-proyecto-detalle',
    standalone: true,
    imports: [
        CommonModule,
        FormsModule,
        RouterModule,
        DragDropModule,
        ProjectControlsComponent,
        ZoomableImageComponent,
        HojasIncidenciasComponent,
        CamionesProyectoComponent,
    ],
    templateUrl: './detalle.component.html',
    styleUrls: ['../../admin-theme.css', './detalle.component.css', './detalle-responsive.css']
})
export class ProyectoDetailComponent implements OnInit {
    proyectoId: number | null = null;
    proyecto: Proyecto | null = null;
    modulos: Modulo[] = [];
    grupos: GrupoBastidor[] = [];
    /** Incidencias que contó la ferralla para cambiar el orden de los bastidores, la última primero. */
    incidenciasOrden: IncidenciaOrden[] = [];
    users: User[] = [];

    loading = false;
    // Module status options
    statusOptions = ['PENDIENTE', 'EN_PROGRESO', 'COMPLETADO'];

    // Import State
    importing = false;
    importProgress = '';
    showModuleImportModal = false;
    /** Subir la tanda apartada de las mesas (sin acero cortado). */
    moduleImportEnEspera = false;
    moduleImportFolderName = '';
    moduleImportCandidates: ModuleImportCandidate[] = [];
    private moduleImportTechnicalDbFile: File | null = null;
    uploadingProjectFile = false;
    updatingSubmoduleId: number | null = null;
    showProjectFilesModal = false;
    // Edificio y planta del forjado.
    edificios: Edificio[] = [];
    private edificiosCargadosPara: number | null = null;
    guardandoEdificio = false;
    edificioError = '';
    guardandoEstado = false;
    estadoError = '';
    readonly plantaTipos: { value: PlantaTipo; label: string; numero: boolean }[] = [
        { value: 'SOTANO', label: 'Sótano', numero: true },
        { value: 'SEMISOTANO', label: 'Semisótano', numero: false },
        { value: 'BAJA', label: 'Planta baja', numero: false },
        { value: 'ENTREPLANTA', label: 'Entreplanta', numero: true },
        { value: 'PLANTA', label: 'Planta', numero: true },
        { value: 'CUBIERTA', label: 'Cubierta', numero: true },
        { value: 'CASETON', label: 'Casetón', numero: true },
    ];
    // Archivar: descargar el .zip y, con el guardado, liberar el espacio.
    showArchiveModal = false;
    archivePreparing = false;
    archiveDownloadStarted = false;
    archiveConfirmed = false;
    archiving = false;
    archiveError = '';
    archiveFileName = '';
    // Planta tipo: un proyecto sin modulos copia los de otro.
    showCopyModal = false;
    copyCandidates: Proyecto[] = [];
    copyFilter = '';
    copySourceId: number | null = null;
    loadingCopyCandidates = false;
    copying = false;
    copyError = '';
    checkingProjectFiles = false;
    projectFileExists: Record<ProjectFileType, boolean> = { despiece: false, etiquetas: false, resumen_kilos: false };
    /** Etiquetas y resumen de kilos: a prueba, solo en staging y en local. */
    readonly enPruebas = enPruebas();
    descargandoEtiquetas = false;
    dropdownOpen = false;
    showFerrallaChangeModal = false;
    pendingFerrallaUrl: string | null = null;
    changingFerralla = false;
    ferrallaChangeError = '';
    savingProjectConfig = false;
    craneLimitDraft: number | string | null = null;
    projectConfigMessage = '';
    editingProjectName = false;
    projectNameDraft = '';
    savingProjectName = false;
    @ViewChild('projectNameInput') projectNameInput?: ElementRef<HTMLInputElement>;
    technicalImporting = false;
    technicalImportStats: TechnicalImportStats | null = null;

    // Photo Gallery State
    showFotosModal = false;
    fotosTarget: { id: number; nombre: string } | null = null;
    fotos: FotoFabricacion[] = [];
    loadingFotos = false;
    downloadingZip = false;
    selectedFotoIndex = 0;
    showBastidorDownloadModal = false;
    selectedDownloadModuloIds: number[] = [];

    // Imported image sequence preview. This is read-only and never touches production state.
    showSecuenciaModal = false;
    secuenciaTarget: { id: number; nombre: string } | null = null;
    secuenciaImagenes: Imagen[] = [];
    secuenciaFase: ModuloFase = 'INFERIOR';
    /** Imagen que se previsualiza: la del player (proyector) o la del monitor. */
    secuenciaPantalla: 'player' | 'monitor' = 'player';
    selectedSecuenciaIndex = 0;
    loadingSecuencia = false;
    secuenciaImageErrors = new Set<number>();
    rackViewOrder: RackViewOrder = 'produccion';

    visibleRackModules(grupo: GrupoBastidor): GrupoBastidorModulo[] {
        return this.rackViewOrder === 'produccion' ? [...grupo.modulos].reverse() : grupo.modulos;
    }

    onProjectControlsSaved(project: Proyecto): void {
        this.proyecto = project;
        this.cdr.detectChanges();
    }

    constructor(
        private route: ActivatedRoute,
        private api: ApiService,
        private cdr: ChangeDetectorRef
    ) { }

    @HostListener('document:click', ['$event'])
    onDocumentClick(event: MouseEvent) {
        const target = event.target as HTMLElement;
        if (!target.closest('.custom-dropdown')) {
            this.dropdownOpen = false;
        }
    }

    @HostListener('document:keydown', ['$event'])
    onDocumentKeydown(event: KeyboardEvent): void {
        if (this.showFerrallaChangeModal && event.key === 'Escape') {
            this.cancelFerrallaChange();
            event.preventDefault();
            return;
        }
        if (this.showModuleImportModal && event.key === 'Escape') {
            this.closeModuleImportSelection();
            event.preventDefault();
            return;
        }
        if (this.showCopyModal && event.key === 'Escape') {
            this.closeCopyModal();
            event.preventDefault();
            return;
        }
        if (!this.showSecuenciaModal) return;
        if (event.key === 'Escape') {
            this.closeSecuenciaModal();
        } else if (event.key === 'ArrowLeft') {
            this.prevSecuenciaImagen();
        } else if (event.key === 'ArrowRight') {
            this.nextSecuenciaImagen();
        } else {
            return;
        }
        event.preventDefault();
    }

    ngOnInit(): void {
        this.route.params.subscribe(params => {
            if (params['id']) {
                this.proyectoId = +params['id'];
                this.loadData();
            }
        });
    }

    loadData() {
        if (!this.proyectoId) return;
        this.loading = true;
        this.loadIncidenciasOrden();
        forkJoin({
            proyecto: this.api.getProyecto(this.proyectoId),
            users: this.api.getUsers(),
            modulos: this.api.getModulos(this.proyectoId),
            grupos: this.api.getGruposBastidor(this.proyectoId)
        }).subscribe({
            next: (data) => {
                if (data && data.proyecto) {
                    this.proyecto = data.proyecto;
                    this.cargarEdificios();
                    this.craneLimitDraft = data.proyecto.peso_maximo_grua_kg;
                    this.projectConfigMessage = '';
                    this.users = data.users || [];
                    this.modulos = data.modulos || [];
                    this.grupos = (data.grupos || []).sort((a, b) => a.indice - b.indice);

                    this.loading = false;
                    this.cdr.detectChanges();
                } else {
                    this.loading = false;
                    this.cdr.detectChanges();
                }
            },
            error: (err: any) => {
                console.error('Error loading project', err);
                this.loading = false;
                this.cdr.detectChanges();
            }
        });
    }

    startProjectNameEdit(): void {
        if (!this.proyecto) return;
        this.projectNameDraft = this.proyecto.nombre;
        this.editingProjectName = true;
        this.cdr.detectChanges();
        this.focusProjectNameInput();
    }

    private focusProjectNameInput(): void {
        setTimeout(() => {
            const input = this.projectNameInput?.nativeElement;
            if (!input) return;
            input.focus();
            input.select();
        });
    }

    cancelProjectNameEdit(): void {
        if (this.savingProjectName) return;
        this.editingProjectName = false;
        this.projectNameDraft = '';
        this.cdr.detectChanges();
    }

    saveProjectName(): void {
        if (!this.proyectoId || !this.proyecto) return;

        const target = this.projectNameDraft.trim();
        if (!target) {
            alert('El nombre del proyecto no puede estar vacio.');
            return;
        }

        if (target === this.proyecto.nombre) {
            this.cancelProjectNameEdit();
            return;
        }

        this.savingProjectName = true;
        this.api.updateProyecto(this.proyectoId, { nombre: target }).subscribe({
            next: (proyecto: Proyecto) => {
                this.proyecto = proyecto;
                this.projectNameDraft = '';
                this.editingProjectName = false;
                this.savingProjectName = false;
                this.cdr.detectChanges();
            },
            error: (err: any) => {
                console.error('Error updating project name', err);
                this.savingProjectName = false;
                alert('No se pudo guardar el nombre del proyecto.');
                this.cdr.detectChanges();
            }
        });
    }

    // =========================================================================
    // DRAG & DROP de modulos entre bastidores + reorder de bastidores
    // =========================================================================
    isDraggingModulo = false;
    /** Id del bastidor desde el que se esta arrastrando un modulo. Permite
     *  habilitar el sort visual solo dentro del bastidor de origen y
     *  evitar que en los demas se vea un placeholder mentiroso en mitad
     *  de la lista (el orden destino lo decide el natural-sort por nombre). */
    isDraggingModuloFrom: number | null = null;
    isDraggingBastidor = false;
    movingModulo = false;
    recalculatingBastidores = false;

    /** ID DOM unico para cada cdkDropList del bastidor (se inyecta a connectedTo). */
    bastidorDropListId(grupo: GrupoBastidor): string {
        return `bastidor-drop-${grupo.id}`;
    }

    /** Lista de IDs a los que cada bastidor se conecta (todos los demas + el slot "nuevo"). */
    connectedDropListIds(currentGrupoId: number): string[] {
        const ids = this.grupos
            .filter(g => g.id !== currentGrupoId)
            .map(g => this.bastidorDropListId(g));
        ids.push('bastidor-drop-new');
        return ids;
    }

    isModuloMovible(modulo: GrupoBastidorModulo): boolean {
        return modulo.movible ?? (modulo.estado === 'PENDIENTE');
    }

    moduloBloqueoTitle(modulo: GrupoBastidorModulo): string {
        return modulo.motivo_bloqueo || 'Este modulo ya no se puede reordenar';
    }

    moduloEstadoOperativo(modulo: GrupoBastidorModulo): GrupoBastidorModulo['estado'] {
        return modulo.estado_operativo || modulo.estado;
    }

    /** Primer modulo bloqueado por estado o avance real. El bastidor inferior
     *  se fabrica desde abajo hacia arriba en el card, por lo que cualquier
     *  modulo nuevo debe quedar visualmente ANTES (encima) de esta frontera.
     *  -1 si todos son pendientes (o el bastidor esta vacio). */
    private _firstLockedIndex(
        grupo: GrupoBastidor,
        excludeModuloId?: number,
    ): number {
        return grupo.modulos
            .filter(m => m.id !== excludeModuloId)
            .findIndex(m => !this.isModuloMovible(m));
    }

    /** Predicate para cdkDropList: impide soltar por debajo del primer
     *  bloqueado, lo que adelantaría el modulo nuevo en la fabricación. */
    bastidorSortPredicate = (
        index: number,
        drag: { data: GrupoBastidorModulo },
        drop: { data: GrupoBastidor },
    ): boolean => {
        const grupo = drop?.data;
        if (!grupo) return true;
        const firstLocked = this._firstLockedIndex(grupo, drag.data.id);
        const remainingCount = grupo.modulos.filter(m => m.id !== drag.data.id).length;
        const canonicalIndex = rackInsertionIndex(index, remainingCount, this.rackViewOrder);
        return firstLocked === -1 || canonicalIndex <= firstLocked;
    };

    onModuloDragStarted(grupo: GrupoBastidor): void {
        this.isDraggingModulo = true;
        this.isDraggingModuloFrom = grupo.id;
    }

    onModuloDragEnded(): void {
        this.isDraggingModulo = false;
        this.isDraggingModuloFrom = null;
    }

    onBastidorDragStarted(): void {
        this.isDraggingBastidor = true;
    }

    onBastidorDragEnded(): void {
        this.isDraggingBastidor = false;
    }

    /** Drop de un modulo en otro bastidor existente (o en el mismo para reordenar). */
    onModuloDropInBastidor(event: CdkDragDrop<GrupoBastidor>): void {
        const modulo = event.item.data as GrupoBastidorModulo;
        const destino = event.container.data as GrupoBastidor;
        const origen = event.previousContainer.data as GrupoBastidor;
        const indexDestino = rackInsertionIndex(event.currentIndex,
            destino.modulos.filter(m => m.id !== modulo.id).length, this.rackViewOrder);

        if (!this.isModuloMovible(modulo)) {
            alert(this.moduloBloqueoTitle(modulo));
            return;
        }

        // Defensa redundante: si por cualquier razon el drop cae debajo de
        // modulos ya fabricados, llevarlo al primer hueco seguro por encima.
        // INF recorre el card en sentido inverso: abajo se fabrica primero.
        const destinoSinArrastrado: GrupoBastidorModulo[] = destino.modulos
            .filter(m => m.id !== modulo.id);
        const firstLocked = destinoSinArrastrado.findIndex(
            m => !this.isModuloMovible(m),
        );
        const indexClamped = firstLocked === -1
            ? indexDestino
            : Math.min(indexDestino, firstLocked);

        const sameGroup = event.previousContainer === event.container;
        if (sameGroup) {
            // Intra-bastidor: solo persiste si cambio realmente de posicion.
            if (event.previousIndex === event.currentIndex) return;
            moveItemInArray(destino.modulos, destino.modulos.findIndex(m => m.id === modulo.id), indexClamped);
        } else {
            transferArrayItem(origen.modulos, destino.modulos, origen.modulos.findIndex(m => m.id === modulo.id), indexClamped);
        }

        this.movingModulo = true;
        this.api.moveModuloEntreBastidores(modulo.id, destino.id, indexClamped).subscribe({
            next: (grupos) => {
                this.grupos = grupos.sort((a, b) => a.indice - b.indice);
                this.movingModulo = false;
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error moviendo modulo', err);
                const detail = err?.error?.detail || 'No se pudo mover el modulo.';
                alert(detail);
                this.movingModulo = false;
                this.loadData();
            }
        });
    }

    /** Drop sobre el card "+" => crear bastidor nuevo. */
    onModuloDropInNewBastidor(event: CdkDragDrop<null>): void {
        const modulo = event.item.data as GrupoBastidorModulo;
        if (!this.isModuloMovible(modulo)) {
            alert(this.moduloBloqueoTitle(modulo));
            return;
        }
        this.movingModulo = true;
        this.api.moveModuloEntreBastidores(modulo.id, null, 0).subscribe({
            next: (grupos) => {
                this.grupos = grupos.sort((a, b) => a.indice - b.indice);
                this.movingModulo = false;
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error creando bastidor nuevo', err);
                alert(err?.error?.detail || 'No se pudo crear el bastidor.');
                this.movingModulo = false;
                this.loadData();
            }
        });
    }

    /** Por qué ha cambiado la ferralla el orden de los bastidores (lo cuenta al pulsar "Ordenar bastidores"). */
    loadIncidenciasOrden(): void {
        const proyectoId = this.proyectoId;
        if (!proyectoId) return;
        this.api.getIncidenciasOrden(proyectoId).subscribe({
            next: incidencias => {
                if (this.proyectoId !== proyectoId) return;
                this.incidenciasOrden = incidencias || [];
                this.cdr.detectChanges();
            },
            error: () => { /* el panel se queda como estaba */ },
        });
    }

    /** Drop de reordenamiento del listado de bastidores. */
    onBastidorDrop(event: CdkDragDrop<GrupoBastidor[]>): void {
        if (event.previousIndex === event.currentIndex) return;
        moveItemInArray(this.grupos, event.previousIndex, event.currentIndex);
        this.cdr.detectChanges();
        if (!this.proyectoId) return;
        const orden = this.grupos.map(g => g.id);
        this.api.reorderBastidores(this.proyectoId, orden).subscribe({
            next: (grupos) => {
                this.grupos = grupos.sort((a, b) => a.indice - b.indice);
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error reordenando bastidores', err);
                alert(err?.error?.detail || 'No se pudo guardar el orden.');
                this.loadData();
            }
        });
    }

    /** Switch de estrategia. Recalcula bastidores en backend. */
    onEstrategiaToggle(nueva: EstrategiaBastidor): void {
        if (!this.proyecto || !this.proyectoId) return;
        if (nueva === this.proyecto.estrategia_bastidor) return;

        const aviso = nueva === 'AISLAR_CENTRAL_GIRADO'
            ? 'Esto rehara los bastidores separando los CENTRAL GIRADO del resto. Los movimientos manuales actuales se perderan. Continuar?'
            : 'Esto rehara los bastidores en orden secuencial. Los movimientos manuales actuales se perderan. Continuar?';
        this.recalculateBastidores(nueva, aviso);
    }

    recalculateCurrentBastidores(): void {
        if (!this.proyecto) return;
        this.recalculateBastidores(
            this.proyecto.estrategia_bastidor,
            'Esto rehara los bastidores con la longitud de la ferralla y el limite de grua actuales. Los movimientos manuales se perderan. Continuar?'
        );
    }

    private recalculateBastidores(
        estrategia: EstrategiaBastidor,
        warning: string
    ): void {
        if (!this.proyecto || !this.proyectoId || !confirm(warning)) return;

        this.recalculatingBastidores = true;
        this.api.recalcularBastidores(this.proyectoId, estrategia).subscribe({
            next: (res) => {
                if (this.proyecto) {
                    this.proyecto.estrategia_bastidor = res.estrategia;
                }
                this.grupos = res.grupos.sort((a, b) => a.indice - b.indice);
                this.recalculatingBastidores = false;
                this.projectConfigMessage = 'Bastidores recalculados con los límites actuales.';
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error recalculando bastidores', err);
                const data = err?.error;
                if (data?.modulos_bloqueantes?.length) {
                    const lista = data.modulos_bloqueantes.slice(0, 10).join(', ');
                    const extra = data.total_bloqueantes > 10
                        ? ` (+${data.total_bloqueantes - 10} mas)` : '';
                    alert(`${data.detail}\n\nBloqueantes: ${lista}${extra}`);
                } else {
                    alert(data?.detail || 'No se pudieron recalcular los bastidores.');
                }
                this.recalculatingBastidores = false;
                this.cdr.detectChanges();
            }
        });
    }

    tipoModuloLabel(tipo: GrupoBastidorModulo['tipo_modulo']): string {
        switch (tipo) {
            case 'CENTRAL': return 'C';
            // 'G' a secas: ningun otro tipo empieza por G, y 'CG' ocupaba
            // demasiado en el chip junto al nombre del modulo.
            case 'CENTRAL_GIRADO': return 'G';
            case 'LADO_LARGO': return 'LL';
            case 'LADO_CORTO': return 'LC';
            case 'ESQUINA': return 'E';
            default: return '';
        }
    }

    tipoModuloFullLabel(tipo: GrupoBastidorModulo['tipo_modulo']): string {
        switch (tipo) {
            case 'CENTRAL': return 'Central';
            case 'CENTRAL_GIRADO': return 'Central girado';
            case 'LADO_LARGO': return 'Lado largo';
            case 'LADO_CORTO': return 'Lado corto';
            case 'ESQUINA': return 'Esquina';
            default: return 'Sin tipo';
        }
    }

    isGrupoCompletado(grupo: GrupoBastidor): boolean {
        if (!grupo.modulos.length) return false;
        return grupo.modulos.every(m => m.estado === 'COMPLETADO' || m.estado === 'CERRADO');
    }

    grupoFotosCount(grupo: GrupoBastidor): number {
        return grupo.modulos.reduce((total, modulo) => total + (modulo.fotos_count || 0), 0);
    }

    hasAnyGrupoFotos(): boolean {
        return this.grupos.some(grupo => this.grupoFotosCount(grupo) > 0);
    }

    grupoDownloadName(grupo: GrupoBastidor): string {
        return grupo.etiqueta || grupo.nombre || `Bastidor ${grupo.indice}`;
    }

    grupoEtiqueta(grupo: GrupoBastidor): string {
        if (grupo.etiqueta) return grupo.etiqueta;
        const base = grupo.nombre || `Bastidor ${grupo.indice}`;
        if (!grupo.sufijo) return base;
        return grupo.nombre ? `${base} ${grupo.sufijo}` : `${base}${grupo.sufijo}`;
    }

    /** Aparta el bastidor de las mesas (sin acero cortado) o lo suelta. */
    toggleEsperaGrupo(grupo: GrupoBastidor, event?: Event): void {
        event?.stopPropagation();
        if (this.movingModulo) return;
        this.applyGrupoPlanAction(
            this.api.esperaBastidor(grupo.id, !grupo.en_espera),
            grupo.en_espera ? 'No se pudo soltar el bastidor.' : 'No se pudo apartar el bastidor.',
        );
    }

    private applyGrupoPlanAction(action: Observable<GrupoBastidor[]>, fallback: string): void {
        this.movingModulo = true;
        this.cdr.detectChanges();
        action.subscribe({
            next: (grupos) => {
                this.grupos = grupos.sort((a, b) => a.indice - b.indice);
                this.movingModulo = false;
                this.cdr.detectChanges();
            },
            error: (err) => {
                this.movingModulo = false;
                alert(err?.error?.detail || fallback);
                this.loadData();
            }
        });
    }

    grupoDownloadModuloIds(grupo: GrupoBastidor): number[] {
        return this.grupoDownloadModulos(grupo)
            .map(modulo => modulo.id);
    }

    grupoDownloadModulos(grupo: GrupoBastidor): GrupoBastidorModulo[] {
        return grupo.modulos
            .filter(modulo => (modulo.fotos_count || 0) > 0)
    }

    // Inline rename state for GrupoBastidor alias.
    editingGrupoId: number | null = null;
    editingGrupoNombre: string = '';

    startEditingGrupo(grupo: GrupoBastidor, event?: Event): void {
        event?.stopPropagation();
        this.editingGrupoId = grupo.id;
        this.editingGrupoNombre = grupo.nombre || '';
    }

    cancelEditingGrupo(): void {
        this.editingGrupoId = null;
        this.editingGrupoNombre = '';
    }

    saveGrupoNombre(grupo: GrupoBastidor): void {
        // Ignore if this callback is re-entered (e.g. Enter triggers save,
        // which unmounts the input, which fires blur -> save again with
        // editingGrupoNombre already cleared).
        if (this.editingGrupoId !== grupo.id) return;

        const target = this.editingGrupoNombre.trim();
        const current = (grupo.nombre || '').trim();

        // Leave edit mode up front so any follow-up blur is a no-op.
        this.editingGrupoId = null;
        this.editingGrupoNombre = '';

        if (target === current) {
            this.cdr.detectChanges();
            return;
        }

        this.api.updateGrupoBastidor(grupo.id, { nombre: target }).subscribe({
            next: (updated) => {
                grupo.nombre = updated.nombre;
                grupo.etiqueta = updated.etiqueta;
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error renaming grupo', err);
                alert('No se pudo guardar el nombre del bastidor.');
                this.cdr.detectChanges();
            }
        });
    }

    reiniciarModulo(moduloId: number, event?: Event): void {
        if (event) event.stopPropagation();
        const confirmed = confirm('Reiniciar este modulo volvera a poner las fases INF y SUP como pendientes. Continuar?');
        if (!confirmed) return;

        this.api.reiniciarModulo(moduloId).subscribe({
            next: () => {
                this.loadData();
            },
            error: (err: any) => {
                console.error('Error reiniciando modulo', err);
                alert('Error al reiniciar el modulo');
                this.cdr.detectChanges();
            }
        });
    }

    reiniciarFaseModulo(
        modulo: GrupoBastidorModulo,
        fase: ModuloFase,
        event?: Event
    ): void {
        event?.stopPropagation();

        const faseLabel = fase === 'INFERIOR' ? 'INF' : 'SUP';
        const detalleSd = fase === 'SUPERIOR'
            ? ' Tambien se repetiran SD_S y SD_D si existen.'
            : '';
        const confirmed = confirm(
            `Reiniciar solo la fase ${faseLabel} de ${modulo.nombre}?${detalleSd} ` +
            'La otra fase se conservara y tendras que volver a planificar.'
        );
        if (!confirmed) return;

        this.api.reiniciarFaseModulo(modulo.id, fase).subscribe({
            next: () => {
                this.loadData();
            },
            error: (err: any) => {
                console.error(`Error reiniciando fase ${fase}`, err);
                alert(`Error al reiniciar la fase ${faseLabel}`);
                this.cdr.detectChanges();
            }
        });
    }

    completarFaseModulo(
        modulo: GrupoBastidorModulo,
        fase: ModuloFase,
        event?: Event
    ): void {
        event?.stopPropagation();
        const faseLabel = fase === 'INFERIOR' ? 'INF' : 'SUP';

        this.api.completarFaseModulo(modulo.id, fase).subscribe({
            next: () => {
                this.loadData();
            },
            error: (err: any) => {
                console.error(`Error completando fase ${fase}`, err);
                alert(`Error al completar la fase ${faseLabel}`);
                this.cdr.detectChanges();
            }
        });
    }

    toggleFaseModulo(
        modulo: GrupoBastidorModulo,
        fase: ModuloFase,
        event: Event
    ): void {
        event.stopPropagation();
        if (getModuloPhaseAction(modulo, fase) === 'restart') {
            this.reiniciarFaseModulo(modulo, fase);
            return;
        }
        this.completarFaseModulo(modulo, fase);
    }

    completarModulo(moduloId: number, event?: Event): void {
        if (event) event.stopPropagation();
        this.api.completarModulo(moduloId).subscribe({
            next: () => {
                this.loadData();
            },
            error: (err: any) => {
                console.error('Error completando modulo', err);
                alert('Error al completar el modulo');
                this.cdr.detectChanges();
            }
        });
    }

    loadModulos() {
        if (!this.proyectoId) return;
        this.loading = true;
        this.api.getModulos(this.proyectoId).subscribe({
            next: (modulos: Modulo[]) => {
                this.modulos = modulos;
                this.loading = false;
                this.cdr.detectChanges();
            },
            error: (err: any) => {
                console.error('Error loading modulos', err);
                this.loading = false;
                this.cdr.detectChanges();
            }
        });
    }

    requestFerrallaChange(userUrl: string | null): void {
        this.dropdownOpen = false;
        if (!this.proyecto || userUrl === this.proyecto.usuario) return;
        this.pendingFerrallaUrl = userUrl;
        this.ferrallaChangeError = '';
        this.showFerrallaChangeModal = true;
    }

    cancelFerrallaChange(): void {
        if (this.changingFerralla) return;
        this.showFerrallaChangeModal = false;
        this.pendingFerrallaUrl = null;
        this.ferrallaChangeError = '';
    }

    confirmFerrallaChange(): void {
        if (!this.proyectoId || !this.showFerrallaChangeModal) return;

        this.changingFerralla = true;
        this.ferrallaChangeError = '';
        this.api.updateProyecto(this.proyectoId, { usuario: this.pendingFerrallaUrl }).subscribe({
            next: (proyecto: Proyecto) => {
                this.proyecto = proyecto;
                this.craneLimitDraft = proyecto.peso_maximo_grua_kg;
                const rackCapacity = Number(proyecto.bastidor_longitud_cm);
                this.grupos = this.grupos.map(group => {
                    const overflowLongitud = group.longitud_total_cm > rackCapacity;
                    return {
                        ...group,
                        capacidad_cm: rackCapacity,
                        overflow_longitud: overflowLongitud,
                        overflow: overflowLongitud || group.overflow_peso,
                    };
                });
                this.projectConfigMessage = this.grupos.length
                    ? 'Ferralla cambiada. Recalcula para aplicar su longitud a los bastidores actuales.'
                    : 'Ferralla cambiada.';
                this.changingFerralla = false;
                this.showFerrallaChangeModal = false;
                this.pendingFerrallaUrl = null;
                this.cdr.detectChanges();
            },
            error: (err: any) => {
                console.error('Error updating ferralla', err);
                this.changingFerralla = false;
                const fieldError = err?.error?.usuario;
                this.ferrallaChangeError = Array.isArray(fieldError)
                    ? fieldError.join(' ')
                    : (fieldError || err?.error?.detail || 'No se pudo cambiar la ferralla.');
                this.cdr.detectChanges();
            }
        });
    }

    getSelectedFerrallaLabel(): string {
        if (!this.proyecto?.usuario) return 'Sin asignar';
        const user = this.users.find(u => u.url === this.proyecto!.usuario);
        return user ? (user.first_name || user.username) : 'Sin asignar';
    }

    getPendingFerrallaLabel(): string {
        if (!this.pendingFerrallaUrl) return 'Sin asignar';
        const user = this.users.find(candidate => candidate.url === this.pendingFerrallaUrl);
        return user ? (user.first_name || user.username) : 'Ferralla desconocida';
    }

    /** Id de la ferralla asignada, para enlazar a su ficha. */
    get proyectoUsuarioId(): number | null {
        const url = this.proyecto?.usuario;
        if (!url) return null;
        const match = /\/users\/(\d+)\//.exec(url);
        return match ? Number(match[1]) : null;
    }

    /**
     * Guarda la carga maxima y, si el proyecto ya tiene bastidores, los rehace
     * con ella. Sin bastidores todavia solo guarda: el limite se aplicara a los
     * que se creen al importar modulos.
     */
    applyCraneLimit(): void {
        this.saveCraneLimit(() => {
            if (this.grupos.length && this.proyecto?.datos_tecnicos_importados) {
                this.recalculateCurrentBastidores();
            }
        });
    }

    saveCraneLimit(afterSave?: () => void): void {
        if (!this.proyectoId || !this.proyecto) return;

        const empty = this.craneLimitDraft === null || this.craneLimitDraft === '';
        const craneLimit = empty ? null : Number(this.craneLimitDraft);
        if (craneLimit !== null && (!Number.isFinite(craneLimit) || craneLimit <= 0)) {
            alert('El peso máximo de la grúa debe ser mayor que 0 o quedar vacío.');
            return;
        }

        this.savingProjectConfig = true;
        this.projectConfigMessage = '';
        this.api.updateProyecto(this.proyectoId, {
            peso_maximo_grua_kg: craneLimit === null ? null : Number(craneLimit.toFixed(2))
        }).subscribe({
            next: (proyecto: Proyecto) => {
                this.proyecto = proyecto;
                this.craneLimitDraft = proyecto.peso_maximo_grua_kg;
                const capacity = proyecto.peso_maximo_grua_kg;
                this.grupos = this.grupos.map(group => {
                    const overflowPeso = capacity !== null && group.peso_total_kg > capacity;
                    return {
                        ...group,
                        capacidad_peso_kg: capacity,
                        overflow_peso: overflowPeso,
                        overflow: group.overflow_longitud || overflowPeso,
                    };
                });
                // Sin bastidores todavia se avisa de que ya queda guardado; si
                // los hay, el recalculo posterior pone su propio mensaje.
                this.projectConfigMessage = this.grupos.length ? '' : 'Límite de grúa guardado.';
                this.savingProjectConfig = false;
                this.cdr.detectChanges();
                afterSave?.();
            },
            error: (err: any) => {
                console.error('Error updating crane limit', err);
                this.savingProjectConfig = false;
                alert(err?.error?.peso_maximo_grua_kg?.[0] || 'Error al guardar el límite de la grúa');
                this.cdr.detectChanges();
            }
        });
    }

    getModuloStatusLabel(estado: Modulo['estado']): string {
        switch (estado) {
            case 'COMPLETADO':
                return 'TERMINADO';
            case 'EN_PROGRESO':
                return 'EN PROCESO';
            case 'CERRADO':
                return 'CERRADO';
            default:
                return 'PENDIENTE';
        }
    }

    updateSubmoduleStatus(modulo: Modulo, phase: 'inferior_hecho' | 'superior_hecho', event: Event): void {
        const input = event.target as HTMLInputElement;
        const checked = input.checked;

        const inferior = phase === 'inferior_hecho' ? checked : modulo.inferior_hecho;
        const superior = phase === 'superior_hecho' ? checked : modulo.superior_hecho;
        const estado = this.computeModuloEstado(inferior, superior, modulo.cerrado);

        this.updatingSubmoduleId = modulo.id;
        this.api.updateModulo(modulo.id, {
            inferior_hecho: inferior,
            superior_hecho: superior,
            estado: estado
        }).subscribe({
            next: (updated: Modulo) => {
                const index = this.modulos.findIndex(m => m.id === modulo.id);
                if (index !== -1) {
                    this.modulos[index] = updated;
                }
                this.updatingSubmoduleId = null;
                this.cdr.detectChanges();
            },
            error: (err: any) => {
                console.error('Error updating submodule status', err);
                this.updatingSubmoduleId = null;
                alert('Error al cambiar el estado del submódulo');
                this.cdr.detectChanges();
            }
        });
    }

    private computeModuloEstado(inferior: boolean, superior: boolean, cerrado: boolean): Modulo['estado'] {
        if (cerrado) {
            return 'CERRADO';
        }
        if (inferior && superior) {
            return 'COMPLETADO';
        }
        if (inferior || superior) {
            return 'EN_PROGRESO';
        }
        return 'PENDIENTE';
    }

    // Get user display name from URL
    getUserName(userUrl: string | null): string {
        if (!userUrl) return 'Sin asignar';
        const user = this.users.find(u => u.url === userUrl);
        return user ? (user.first_name || user.username) : 'Sin asignar';
    }

    async importModulesFromFolder(): Promise<void> {
        if (!this.proyectoId || this.importing) return;

        try {
            const projectHandle = await (window as any).showDirectoryPicker();
            if (!projectHandle) return;

            this.importing = true;
            this.importProgress = `Analizando carpeta: ${projectHandle.name}...`;
            this.cdr.detectChanges();

            const { candidates, technicalDbFile, rootIssues } = await scanModuleImportFolder(
                projectHandle,
                this.modulos.map(modulo => modulo.nombre),
                folderName => {
                    this.importProgress = `Revisando módulo: ${folderName}...`;
                    this.cdr.detectChanges();
                }
            );
            if (candidates.length === 0) {
                this.importing = false;
                this.importProgress = '';
                alert('No se encontraron módulos con carpetas INF, SUP, SD_S o SD_D.');
                this.cdr.detectChanges();
                return;
            }

            this.moduleImportFolderName = projectHandle.name;
            this.moduleImportCandidates = candidates;
            this.moduleImportTechnicalDbFile = technicalDbFile;
            this.showModuleImportModal = true;
            this.importing = false;
            this.importProgress = '';
            this.cdr.detectChanges();
            if (rootIssues.length) {
                alert([
                    'La carpeta contiene incidencias en los archivos generales:',
                    '',
                    ...rootIssues.map(issue => `• ${issue}`),
                ].join('\n'));
            }
        } catch (err: any) {
            this.importing = false;
            this.importProgress = '';
            if (err.name !== 'AbortError') {
                console.error('Error reading folder:', err);
                alert('Error leyendo la carpeta: ' + err.message);
            }
            this.cdr.detectChanges();
        }
    }

    get selectedModuleImportCount(): number {
        return this.moduleImportCandidates.filter(candidate => candidate.selected).length;
    }

    /** Megas de lo seleccionado (player y monitor). */
    get selectedModuleImportMb(): number {
        const bytes = this.moduleImportCandidates
            .filter(candidate => candidate.selected)
            .reduce((total, candidate) => total + (candidate.totalBytes || 0), 0);
        return Math.round(bytes / (1024 * 1024));
    }

    /** Una subida no puede pasar de 450 MB: con monitor, mejor por tandas. */
    get moduleImportTooLarge(): boolean {
        return this.selectedModuleImportMb * 1024 * 1024 > MODULE_IMPORT_MAX_UPLOAD_BYTES;
    }

    get newModuleImportCount(): number {
        return this.moduleImportCandidates.filter(
            candidate => candidate.valid && !candidate.alreadyImported
        ).length;
    }

    get invalidModuleImportCount(): number {
        return this.moduleImportCandidates.filter(candidate => !candidate.valid).length;
    }

    selectOnlyNewModuleImports(): void {
        this.moduleImportCandidates.forEach(candidate => {
            candidate.selected = candidate.valid && !candidate.alreadyImported;
        });
    }

    clearModuleImportSelection(): void {
        this.moduleImportCandidates.forEach(candidate => candidate.selected = false);
    }

    closeModuleImportSelection(): void {
        this.showModuleImportModal = false;
        this.moduleImportFolderName = '';
        this.moduleImportCandidates = [];
        this.moduleImportTechnicalDbFile = null;
    }

    confirmModuleImportSelection(): void {
        if (!this.proyectoId || this.selectedModuleImportCount === 0 || this.moduleImportTooLarge) return;

        const selectedCandidates = this.moduleImportCandidates.filter(candidate => candidate.selected);
        const invalidCandidates = this.moduleImportCandidates.filter(candidate => !candidate.valid);
        const technicalDbFile = this.moduleImportTechnicalDbFile;
        this.showModuleImportModal = false;
        void this.uploadSelectedModules(
            selectedCandidates,
            technicalDbFile,
            invalidCandidates
        );
    }

    private async uploadSelectedModules(
        selectedCandidates: ModuleImportCandidate[],
        technicalDbFile: File | null,
        invalidCandidates: ModuleImportCandidate[] = []
    ): Promise<void> {
        if (!this.proyectoId) return;

        this.importing = true;
        const formData = new FormData();
        const modulesData: any[] = [];

        try {
            for (const candidate of selectedCandidates) {
                this.importProgress = `Procesando módulo: ${candidate.moduleName}...`;
                this.cdr.detectChanges();

                modulesData.push(
                    appendModuleImportCandidate(formData, candidate)
                );
            }

            this.importProgress = 'Subiendo datos...';
            this.cdr.detectChanges();
            formData.append('modulos', JSON.stringify(modulesData));
            formData.append('strict_validation', 'true');
            if (this.moduleImportEnEspera) formData.append('en_espera', 'true');
            formData.append('client_module_errors', JSON.stringify(
                invalidCandidates.map(candidate => ({
                    module: candidate.moduleName,
                    folder: candidate.folderName,
                    errors: candidate.issues,
                }))
            ));
            if (technicalDbFile) {
                formData.append('technical_file', technicalDbFile);
            }

            this.closeModuleImportSelection();
            this.api.importProjectStructure(this.proyectoId, formData).subscribe({
                next: (res) => {
                    this.importing = false;
                    this.importProgress = '';
                    const stats = res.stats;
                    const lines: string[] = [
                        'Módulos importados correctamente.',
                        '',
                        `• Módulos creados: ${stats.modulos || 0}`,
                        `• Imágenes cargadas: ${stats.imagenes || 0}`,
                        `• Despiece: ${stats.despiece_cargado ? 'sí' : 'no'}`,
                    ];
                    if (technicalDbFile) {
                        lines.push(stats.base_tecnica_actualizada
                            ? `• Base de datos técnica: guardada y aplicada (${stats.detalles_fase || 0} fases)`
                            : '• Base de datos técnica: no se pudo importar');
                    } else if (stats.detalles_fase) {
                        lines.push(
                            `• Datos técnicos recuperados de la base guardada: ${stats.detalles_fase} fases`
                        );
                    }
                    if (stats.errors?.length) {
                        lines.push('', `⚠ ${stats.errors.length} incidencias:`);
                        for (const moduleError of stats.module_errors || []) {
                            lines.push(
                                `• ${moduleError.module}: ${moduleError.errors.join(' ')}`
                            );
                        }
                    }
                    alert(lines.join('\n'));
                    this.loadData();
                },
                error: (err) => {
                    console.error('Error uploading modules', err);
                    this.importing = false;
                    this.importProgress = '';
                    alert(
                        err?.error?.message ||
                        err?.error?.detail ||
                        'Error importando los módulos'
                    );
                    this.cdr.detectChanges();
                }
            });
        } catch (err: any) {
            console.error('Error reading selected module folders', err);
            this.importing = false;
            this.importProgress = '';
            this.closeModuleImportSelection();
            alert('Error leyendo los módulos seleccionados: ' + err.message);
            this.cdr.detectChanges();
        }
    }

    triggerTechnicalDataUpload(fileInput: HTMLInputElement): void {
        fileInput.value = '';
        fileInput.click();
    }

    onTechnicalDataSelected(event: Event): void {
        if (!this.proyectoId) return;

        const input = event.target as HTMLInputElement;
        const file = input.files?.[0];
        if (!file) return;

        const lowerName = file.name.toLowerCase();
        const validExtensions = ['.json', '.csv', '.db', '.sqlite', '.sqlite3'];
        if (!validExtensions.some(extension => lowerName.endsWith(extension))) {
            alert('El fichero técnico debe ser JSON, CSV o SQLite.');
            return;
        }

        this.technicalImporting = true;
        this.technicalImportStats = null;

        const formData = new FormData();
        formData.append('technical_file', file);

        this.api.importProjectTechnicalData(this.proyectoId, formData).subscribe({
            next: (result) => {
                this.technicalImporting = false;
                this.technicalImportStats = result.stats;
                this.loadData();
                this.cdr.detectChanges();
            },
            error: (err: any) => {
                console.error('Error importing technical data', err);
                this.technicalImporting = false;
                alert(err?.error?.detail || 'Error importando los datos técnicos');
                this.cdr.detectChanges();
            }
        });
    }

    getDetalleFase(modulo: Modulo, fase: 'INFERIOR' | 'SUPERIOR'): DetalleModuloFase | null {
        return modulo.detalles_fase?.find(detalle => detalle.fase === fase) || null;
    }

    hasDetallesTecnicos(modulo: Modulo): boolean {
        return !!modulo.detalles_fase?.length || !!modulo.ancho_cm;
    }

    formatDetailValue(value: string | number | null | undefined, suffix = ''): string {
        if (value === null || value === undefined || value === '') {
            return '';
        }
        return `${value}${suffix}`;
    }

    triggerProjectFileUpload(fileInput: HTMLInputElement): void {
        fileInput.value = '';
        fileInput.click();
    }

    /** Edificios de la ferralla del proyecto (un edificio es de una sola ferralla). */
    cargarEdificios(): void {
        const ferralla = this.proyectoUsuarioId;
        if (!ferralla || this.edificiosCargadosPara === ferralla) return;
        this.edificiosCargadosPara = ferralla;
        this.api.getEdificios(ferralla).subscribe({
            next: edificios => { this.edificios = edificios; this.cdr.detectChanges(); },
            error: () => { this.edificiosCargadosPara = null; },
        });
    }

    edificiosOpciones(): { id: number; nombre: string }[] {
        const lista = this.edificios.map(e => ({ id: e.id, nombre: e.nombre }));
        const actual = this.proyecto?.edificio;
        if (actual && !lista.some(e => e.id === actual)) {
            lista.unshift({ id: actual, nombre: this.proyecto?.edificio_nombre || 'Edificio' });
        }
        return lista;
    }

    plantaConNumero(tipo: PlantaTipo | null | undefined): boolean {
        return !!this.plantaTipos.find(t => t.value === tipo)?.numero;
    }

    cambiarEdificio(edificio: number | null): void {
        this.guardarEdificioPlanta({ edificio });
    }

    nuevoEdificio(): void {
        const ferralla = this.proyectoUsuarioId;
        const nombre = prompt('Nombre del edificio (por ejemplo RIPAGAINA108_BH)')?.trim();
        if (!ferralla || !nombre || this.guardandoEdificio) return;
        this.guardandoEdificio = true;
        this.edificioError = '';
        this.api.createEdificio({ nombre, usuario: ferralla }).subscribe({
            next: edificio => {
                this.edificios = [...this.edificios, edificio];
                this.guardandoEdificio = false;
                this.guardarEdificioPlanta({ edificio: edificio.id });
            },
            error: err => this.mostrarErrorEdificio(err),
        });
    }

    cambiarPlanta(tipo: PlantaTipo | null, numero: number | null): void {
        const conNumero = this.plantaConNumero(tipo);
        this.guardarEdificioPlanta({
            planta_tipo: tipo,
            planta_numero: conNumero && numero != null && Number.isFinite(numero) ? numero : null,
        });
    }

    /** En estudio (fantasma): Moden lo simula en la planificacion y la ferralla no lo ve.
     *  Al enviarselo le llega como proyecto nuevo, pendiente de aceptar. */
    cambiarFantasma(fantasma: boolean): void {
        if (!this.proyecto || this.guardandoEstado) return;
        const ferralla = this.getSelectedFerrallaLabel();
        const aviso = fantasma
            ? `¿Pasar ${this.proyecto.nombre} a estudio? ${ferralla} dejará de verlo.`
            : `¿Enviar ${this.proyecto.nombre} a ${ferralla}? Le llegará como proyecto nuevo, pendiente de aceptar.`;
        if (!confirm(aviso)) return;
        this.guardandoEstado = true;
        this.estadoError = '';
        this.api.updateProyecto(this.proyecto.id, { fantasma }).subscribe({
            next: proyecto => {
                this.proyecto = proyecto;
                this.guardandoEstado = false;
                this.cdr.detectChanges();
            },
            error: err => {
                const detalle = err?.error?.fantasma ?? err?.error?.detail;
                this.estadoError = (Array.isArray(detalle) ? detalle[0] : detalle) || 'No se pudo cambiar el estado.';
                this.guardandoEstado = false;
                this.cdr.detectChanges();
            },
        });
    }

    private guardarEdificioPlanta(datos: Partial<Proyecto>): void {
        if (!this.proyecto || this.guardandoEdificio) return;
        this.guardandoEdificio = true;
        this.edificioError = '';
        this.api.updateProyecto(this.proyecto.id, datos).subscribe({
            next: proyecto => {
                this.proyecto = proyecto;
                this.guardandoEdificio = false;
                this.cdr.detectChanges();
            },
            error: err => this.mostrarErrorEdificio(err),
        });
    }

    private mostrarErrorEdificio(err: any): void {
        const detalle = err?.error?.edificio ?? err?.error?.nombre ?? err?.error?.detail;
        this.edificioError = (Array.isArray(detalle) ? detalle[0] : detalle) || 'No se pudo guardar el edificio.';
        this.guardandoEdificio = false;
        this.cdr.detectChanges();
    }

    openArchiveModal(): void {
        this.archivePreparing = false;
        this.archiveDownloadStarted = false;
        this.archiveConfirmed = false;
        this.archiving = false;
        this.archiveError = '';
        this.archiveFileName = '';
        this.showArchiveModal = true;
    }

    closeArchiveModal(): void {
        if (this.archiving) return;
        this.showArchiveModal = false;
    }

    downloadArchive(): void {
        if (!this.proyecto || this.archivePreparing || this.archiving) return;
        this.archivePreparing = true;
        this.archiveError = '';
        this.api.prepararArchivoProyecto(this.proyecto.id).subscribe({
            next: ({ url, nombre }) => {
                this.archivePreparing = false;
                this.archiveDownloadStarted = true;
                this.archiveFileName = nombre;
                this.startDownload(url);
                this.cdr.detectChanges();
            },
            error: err => {
                this.archivePreparing = false;
                this.archiveError = err?.error?.detail || 'No se pudo preparar el archivo.';
                this.cdr.detectChanges();
            },
        });
    }

    /** Descarga normal del navegador: el .zip (~1 GB) no pasa por la memoria de la página. */
    startDownload(url: string): void {
        window.location.assign(url);
    }

    confirmArchive(): void {
        if (!this.proyecto || !this.archiveConfirmed || this.archiving) return;
        this.archiving = true;
        this.archiveError = '';
        this.api.archivarProyecto(this.proyecto.id).subscribe({
            next: proyecto => {
                this.archiving = false;
                this.proyecto = proyecto;
                this.showArchiveModal = false;
                this.cdr.detectChanges();
            },
            error: err => {
                this.archiving = false;
                this.archiveError = err?.error?.detail || 'No se pudo archivar el proyecto.';
                this.cdr.detectChanges();
            },
        });
    }

    openCopyModal(): void {
        if (!this.proyecto) return;
        const { id, nombre } = this.proyecto;
        this.copyFilter = '';
        this.copySourceId = null;
        this.copyError = '';
        this.copyCandidates = [];
        this.loadingCopyCandidates = true;
        this.showCopyModal = true;
        this.api.getProyectos().subscribe({
            next: proyectos => {
                // Los de la misma obra primero: empiezan igual que este.
                this.copyCandidates = proyectos
                    .filter(p => p.id !== id && !p.archivado_at && (p.modulos_count ?? 0) > 0)
                    .sort((a, b) => prefijoComun(b.nombre, nombre) - prefijoComun(a.nombre, nombre)
                        || a.nombre.localeCompare(b.nombre, 'es', { numeric: true }));
                this.loadingCopyCandidates = false;
                this.cdr.detectChanges();
            },
            error: () => {
                this.loadingCopyCandidates = false;
                this.copyError = 'No se pudieron cargar los proyectos.';
                this.cdr.detectChanges();
            },
        });
    }

    get filteredCopyCandidates(): Proyecto[] {
        const filtro = this.copyFilter.trim().toLowerCase();
        return filtro ? this.copyCandidates.filter(p => p.nombre.toLowerCase().includes(filtro)) : this.copyCandidates;
    }

    closeCopyModal(): void {
        if (this.copying) return;
        this.showCopyModal = false;
    }

    confirmCopy(): void {
        if (!this.proyecto || this.copySourceId === null || this.copying) return;
        this.copying = true;
        this.copyError = '';
        this.api.copiarProyectoDe(this.proyecto.id, this.copySourceId).subscribe({
            next: proyecto => {
                this.copying = false;
                this.proyecto = proyecto;
                this.showCopyModal = false;
                this.loadData();
            },
            error: err => {
                this.copying = false;
                this.copyError = err?.error?.detail || 'No se pudo copiar el proyecto.';
                this.cdr.detectChanges();
            },
        });
    }

    openProjectFilesModal(event?: Event): void {
        if (event) {
            event.stopPropagation();
        }
        this.showProjectFilesModal = true;
        this.refreshProjectFileAvailability();
    }

    closeProjectFilesModal(): void {
        this.showProjectFilesModal = false;
        this.projectFileExists = { despiece: false, etiquetas: false, resumen_kilos: false };
        this.checkingProjectFiles = false;
    }

    onProjectFileSelected(event: Event, fileType: ProjectFileType): void {
        const input = event.target as HTMLInputElement;
        const file = input.files?.[0];
        if (!file) return;
        if (!this.proyectoId) return;

        const fileName = file.name.toLowerCase();
        const soloExcel = PROJECT_FILE_EXCEL[fileType];
        if (soloExcel && !EXCEL_EXTENSIONS.some(extension => fileName.endsWith(extension))) {
            alert(soloExcel);
            input.value = '';
            return;
        }
        input.value = '';

        const formData = new FormData();
        const fieldName = PROJECT_FILE_FIELDS[fileType];
        formData.append(fieldName, file);

        this.uploadingProjectFile = true;
        this.api.updateProyectoFiles(this.proyectoId, formData).subscribe({
            next: (updatedProject) => {
                this.proyecto = updatedProject;
                this.uploadingProjectFile = false;
                this.refreshProjectFileAvailability();
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error updating project files', err);
                this.uploadingProjectFile = false;
                alert(err?.error?.[fieldName]?.[0]
                    || 'No se pudo actualizar el archivo del proyecto.');
                this.cdr.detectChanges();
            }
        });
    }

    getProjectFileUrl(fileType: ProjectFileType): string | null {
        const rawUrl = this.proyecto?.[PROJECT_FILE_FIELDS[fileType]];
        return this.toAbsoluteFileUrl(rawUrl ?? null);
    }

    openProjectFile(fileType: ProjectFileType): void {
        const canOpen = this.projectFileExists[fileType];
        if (!canOpen) return;
        const url = this.getProjectFileUrl(fileType);
        if (!url) return;
        window.open(url, '_blank', 'noopener');
    }

    /** Quita el fichero subido (las etiquetas vuelven a ser las de la aplicacion). */
    removeProjectFile(fileType: ProjectFileType): void {
        if (!this.proyectoId || this.uploadingProjectFile) return;
        this.uploadingProjectFile = true;
        this.api.updateProyecto(this.proyectoId, { [PROJECT_FILE_FIELDS[fileType]]: null }).subscribe({
            next: (updatedProject) => {
                this.proyecto = updatedProject;
                this.uploadingProjectFile = false;
                this.refreshProjectFileAvailability();
                this.cdr.detectChanges();
            },
            error: () => {
                this.uploadingProjectFile = false;
                alert('No se pudo quitar el archivo.');
                this.cdr.detectChanges();
            },
        });
    }

    /** Las etiquetas que descarga la ferralla: las subidas o las de la aplicacion. */
    descargarEtiquetas(): void {
        if (!this.proyectoId || this.descargandoEtiquetas) return;
        const proyecto = this.proyecto;
        this.descargandoEtiquetas = true;
        this.api.descargarEtiquetas(this.proyectoId).subscribe({
            next: (respuesta) => {
                this.descargandoEtiquetas = false;
                if (respuesta.body) {
                    const url = window.URL.createObjectURL(respuesta.body);
                    const enlace = document.createElement('a');
                    enlace.href = url;
                    enlace.download = nombreDescarga(respuesta.headers.get('Content-Disposition'), `Etiquetas ${proyecto?.nombre ?? ''}.pdf`);
                    enlace.click();
                    window.URL.revokeObjectURL(url);
                }
                this.cdr.detectChanges();
            },
            error: () => {
                this.descargandoEtiquetas = false;
                alert('No se han podido descargar las etiquetas.');
                this.cdr.detectChanges();
            },
        });
    }

    /** "etiquetas.prn" de "/media/etiquetas/etiquetas.prn". */
    nombreArchivo(url: string | null | undefined): string {
        return url ? decodeURIComponent(url.split('/').pop() || '') : '';
    }

    private async refreshProjectFileAvailability(): Promise<void> {
        this.checkingProjectFiles = true;
        const tipos: ProjectFileType[] = ['despiece', 'etiquetas', 'resumen_kilos'];
        const existen = await Promise.all(tipos.map(tipo => this.checkFileReachable(this.getProjectFileUrl(tipo))));
        tipos.forEach((tipo, i) => this.projectFileExists[tipo] = existen[i]);
        this.checkingProjectFiles = false;
        this.cdr.detectChanges();
    }

    private async checkFileReachable(url: string | null): Promise<boolean> {
        if (!url) return false;
        try {
            const res = await fetch(url, { method: 'HEAD' });
            return res.ok;
        } catch {
            return false;
        }
    }

    private toAbsoluteFileUrl(url: string | null): string | null {
        if (!url) return null;
        if (/^https?:\/\//i.test(url)) return url;

        const apiBase = environment.apiUrl;
        let apiOrigin = '';
        if (/^https?:\/\//i.test(apiBase)) {
            apiOrigin = new URL(apiBase).origin;
        }

        if (url.startsWith('/')) {
            return apiOrigin ? `${apiOrigin}${url}` : url;
        }
        return apiOrigin ? `${apiOrigin}/${url}` : `/${url}`;
    }

    // =========================================================================
    // IMPORTED IMAGE SEQUENCE PREVIEW (READ-ONLY)
    // =========================================================================
    openSecuenciaModal(modulo: { id: number; nombre: string }, event?: Event): void {
        event?.stopPropagation();
        this.secuenciaTarget = { id: modulo.id, nombre: modulo.nombre };
        this.showSecuenciaModal = true;
        this.secuenciaImagenes = [];
        this.secuenciaFase = 'INFERIOR';
        this.secuenciaPantalla = 'player';
        this.selectedSecuenciaIndex = 0;
        this.secuenciaImageErrors.clear();
        this.loadingSecuencia = true;

        this.api.getModuloImagenes(modulo.id).subscribe({
            next: (imagenes) => {
                this.secuenciaImagenes = [...imagenes].sort((a, b) =>
                    a.fase.localeCompare(b.fase) || a.orden - b.orden || a.version - b.version
                );
                if (!this.secuenciaImagenes.some(imagen => imagen.fase === 'INFERIOR')) {
                    this.secuenciaFase = 'SUPERIOR';
                }
                this.selectedSecuenciaIndex = 0;
                this.loadingSecuencia = false;
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error loading imported image sequence', err);
                this.loadingSecuencia = false;
                this.cdr.detectChanges();
            }
        });
    }

    closeSecuenciaModal(): void {
        this.showSecuenciaModal = false;
        this.secuenciaTarget = null;
        this.secuenciaImagenes = [];
        this.selectedSecuenciaIndex = 0;
        this.secuenciaImageErrors.clear();
    }

    get secuenciaImagenesFase(): Imagen[] {
        return this.secuenciaImagenes.filter(imagen => imagen.fase === this.secuenciaFase);
    }

    get secuenciaImagenActual(): Imagen | null {
        return this.secuenciaImagenesFase[this.selectedSecuenciaIndex] || null;
    }

    secuenciaFaseCount(fase: ModuloFase): number {
        return this.secuenciaImagenes.filter(imagen => imagen.fase === fase).length;
    }

    secuenciaMarcadoresCount(): number {
        return this.secuenciaImagenes.filter(imagen => !!this.getSecuenciaMarker(imagen)).length;
    }

    selectSecuenciaFase(fase: ModuloFase, pantalla: 'player' | 'monitor' = 'player'): void {
        // Misma fase, otra pantalla: se queda en el mismo paso para comparar.
        if (fase !== this.secuenciaFase) this.selectedSecuenciaIndex = 0;
        this.secuenciaFase = fase;
        this.secuenciaPantalla = pantalla;
    }

    /** Imagenes de monitor de una fase (0 si el modulo no las trae). */
    secuenciaMonitorCount(fase: ModuloFase): number {
        return this.secuenciaImagenes.filter(imagen => imagen.fase === fase && !!imagen.url_monitor).length;
    }

    selectSecuenciaImagen(index: number): void {
        if (index < 0 || index >= this.secuenciaImagenesFase.length) return;
        this.selectedSecuenciaIndex = index;
    }

    prevSecuenciaImagen(): void {
        if (this.selectedSecuenciaIndex > 0) this.selectedSecuenciaIndex--;
    }

    nextSecuenciaImagen(): void {
        if (this.selectedSecuenciaIndex < this.secuenciaImagenesFase.length - 1) {
            this.selectedSecuenciaIndex++;
        }
    }

    getSecuenciaImagenUrl(imagen: Imagen): string {
        if (this.secuenciaPantalla === 'monitor' && imagen.url_monitor) {
            return this.toAbsoluteFileUrl(imagen.url_monitor) || '';
        }
        return this.toAbsoluteFileUrl(imagen.src || imagen.url) || '';
    }

    /** Nombre del archivo que se ve: el del monitor en su pestaña. */
    getSecuenciaArchivoVisible(imagen: Imagen): string {
        if (this.secuenciaPantalla === 'monitor' && imagen.monitor_nombre) return imagen.monitor_nombre;
        return this.getSecuenciaArchivoNombre(imagen);
    }

    getSecuenciaArchivoNombre(imagen: Imagen): string {
        if (imagen.archivo_nombre) return imagen.archivo_nombre;
        const rawName = (imagen.url || '').split('/').pop() || imagen.nombre;
        try {
            return decodeURIComponent(rawName);
        } catch {
            return rawName;
        }
    }

    getSecuenciaMarker(imagen: Imagen): 'WARNING' | 'CHECK' | 'FOTO' | null {
        const fileName = this.getSecuenciaArchivoNombre(imagen).toUpperCase();
        if (fileName.includes('WARNING')) return 'WARNING';
        if (/(CHECK|CHCK|COMPROB)/.test(fileName)) return 'CHECK';
        if (fileName.includes('FOTO')) return 'FOTO';
        return null;
    }

    onSecuenciaImageError(imagen: Imagen): void {
        this.secuenciaImageErrors.add(imagen.id);
        this.cdr.detectChanges();
    }

    // =========================================================================
    // PHOTO GALLERY
    // =========================================================================
    openBastidorDownloadModal(event?: Event): void {
        event?.stopPropagation();
        const gruposConFotos = this.grupos.filter(grupo => this.grupoFotosCount(grupo) > 0);
        const terminadosConFotos = gruposConFotos.filter(grupo => this.isGrupoCompletado(grupo));
        const preselected = terminadosConFotos.length ? terminadosConFotos : gruposConFotos;

        this.selectedDownloadModuloIds = preselected.flatMap(grupo => this.grupoDownloadModuloIds(grupo));
        this.showBastidorDownloadModal = true;
        this.cdr.detectChanges();
    }

    closeBastidorDownloadModal(): void {
        if (this.downloadingZip) return;
        this.showBastidorDownloadModal = false;
        this.selectedDownloadModuloIds = [];
        this.cdr.detectChanges();
    }

    isDownloadGrupoSelected(grupo: GrupoBastidor): boolean {
        const moduloIds = this.grupoDownloadModuloIds(grupo);
        return moduloIds.length > 0
            && moduloIds.every(id => this.selectedDownloadModuloIds.includes(id));
    }

    isDownloadGrupoIndeterminate(grupo: GrupoBastidor): boolean {
        const moduloIds = this.grupoDownloadModuloIds(grupo);
        if (moduloIds.length === 0) return false;
        const selectedCount = moduloIds.filter(id => this.selectedDownloadModuloIds.includes(id)).length;
        return selectedCount > 0 && selectedCount < moduloIds.length;
    }

    toggleDownloadGrupo(grupo: GrupoBastidor, event: Event): void {
        const checked = (event.target as HTMLInputElement).checked;
        const moduloIds = this.grupoDownloadModuloIds(grupo);
        if (checked) {
            this.selectedDownloadModuloIds = Array.from(new Set([
                ...this.selectedDownloadModuloIds,
                ...moduloIds,
            ]));
        } else {
            this.selectedDownloadModuloIds = this.selectedDownloadModuloIds
                .filter(id => !moduloIds.includes(id));
        }
    }

    isDownloadModuloSelected(modulo: GrupoBastidorModulo): boolean {
        return this.selectedDownloadModuloIds.includes(modulo.id);
    }

    toggleDownloadModulo(modulo: GrupoBastidorModulo, event: Event): void {
        const checked = (event.target as HTMLInputElement).checked;
        if (checked) {
            if (!this.selectedDownloadModuloIds.includes(modulo.id)) {
                this.selectedDownloadModuloIds = [...this.selectedDownloadModuloIds, modulo.id];
            }
        } else {
            this.selectedDownloadModuloIds = this.selectedDownloadModuloIds
                .filter(id => id !== modulo.id);
        }
    }

    selectDownloadGrupos(mode: 'terminados' | 'conFotos' | 'none'): void {
        if (mode === 'none') {
            this.selectedDownloadModuloIds = [];
            return;
        }

        const grupos = this.grupos.filter(grupo => {
            const hasFotos = this.grupoFotosCount(grupo) > 0;
            return mode === 'conFotos'
                ? hasFotos
                : hasFotos && this.isGrupoCompletado(grupo);
        });
        this.selectedDownloadModuloIds = grupos.flatMap(grupo => this.grupoDownloadModuloIds(grupo));
    }

    selectedDownloadGruposCount(): number {
        return this.grupos.filter(grupo => {
            const moduloIds = this.grupoDownloadModuloIds(grupo);
            return moduloIds.some(id => this.selectedDownloadModuloIds.includes(id));
        }).length;
    }

    selectedDownloadModulosCount(): number {
        return this.selectedDownloadModuloIds.length;
    }

    selectedDownloadFotosCount(): number {
        return this.grupos
            .flatMap(grupo => grupo.modulos)
            .filter(modulo => this.selectedDownloadModuloIds.includes(modulo.id))
            .reduce((total, modulo) => total + (modulo.fotos_count || 0), 0);
    }

    openFotosModal(modulo: { id: number; nombre: string }, event?: Event): void {
        if (event) event.stopPropagation();
        this.fotosTarget = { id: modulo.id, nombre: modulo.nombre };
        this.showFotosModal = true;
        this.selectedFotoIndex = 0;
        this.loadFotos(modulo.id);
    }

    closeFotosModal(): void {
        this.showFotosModal = false;
        this.fotosTarget = null;
        this.fotos = [];
        this.selectedFotoIndex = 0;
    }

    prevFoto(): void {
        if (this.selectedFotoIndex > 0) this.selectedFotoIndex--;
    }

    nextFoto(): void {
        if (this.selectedFotoIndex < this.fotos.length - 1) this.selectedFotoIndex++;
    }

    loadFotos(moduloId: number): void {
        this.loadingFotos = true;
        this.api.getFotos({ modulo: moduloId }).subscribe({
            next: (fotos) => {
                this.fotos = fotos;
                this.loadingFotos = false;
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error loading fotos', err);
                this.loadingFotos = false;
                this.cdr.detectChanges();
            }
        });
    }

    getFotoUrl(foto: FotoFabricacion): string {
        return this.toAbsoluteFileUrl(foto.url) || '';
    }

    downloadSelectedBastidores(): void {
        if (!this.proyectoId || this.selectedDownloadModuloIds.length === 0) {
            alert('Selecciona al menos un modulo con fotos.');
            return;
        }

        this.downloadingZip = true;
        const moduloIds = [...this.selectedDownloadModuloIds];

        this.api.downloadFotosZip({
            proyecto: this.proyectoId,
            modulo: moduloIds
        }).subscribe({
            next: (blob) => {
                const url = window.URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = moduloIds.length === 1 ? 'fotos_modulo.zip' : 'fotos_modulos.zip';
                a.click();
                window.URL.revokeObjectURL(url);
                this.downloadingZip = false;
                this.showBastidorDownloadModal = false;
                this.selectedDownloadModuloIds = [];
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error downloading ZIP', err);
                this.downloadingZip = false;
                alert('Error descargando fotos');
                this.cdr.detectChanges();
            }
        });
    }

    eliminarModulo(modulo: GrupoBastidorModulo, event?: Event): void {
        event?.stopPropagation();
        const fotosCount = modulo.fotos_count || 0;
        const fotosWarning = fotosCount > 0
            ? ` Tambien se eliminaran ${fotosCount} foto${fotosCount === 1 ? '' : 's'} asociada${fotosCount === 1 ? '' : 's'}.`
            : '';
        const confirmed = confirm(
            `Eliminar definitivamente ${modulo.nombre}? ` +
            'Se quitaran sus imagenes y sus asignaciones de las mesas.' +
            fotosWarning + ' Esta accion no se puede deshacer.'
        );
        if (!confirmed) return;

        this.api.deleteModulo(modulo.id, true).subscribe({
            next: () => this.loadData(),
            error: (err: any) => {
                console.error('Error eliminando modulo', err);
                alert(err?.error?.detail || 'No se pudo eliminar el modulo.');
                this.cdr.detectChanges();
            }
        });
    }

    /** Modulos del bastidor entero: los suyos y los de sus partes de fabricacion. */
    modulosDeBastidor(grupo: GrupoBastidor): GrupoBastidorModulo[] {
        return this.grupos
            .filter(g => g.id === grupo.id || g.dividido_de === grupo.id)
            .flatMap(g => g.modulos);
    }

    puedeEliminarBastidor(grupo: GrupoBastidor): boolean {
        return !grupo.es_division && this.modulosDeBastidor(grupo).every(m =>
            m.estado === 'PENDIENTE' && !m.inferior_hecho && !m.superior_hecho && !m.cerrado
        );
    }

    eliminarBastidor(grupo: GrupoBastidor, event?: Event): void {
        event?.stopPropagation();
        if (this.movingModulo) return;
        const modulos = this.modulosDeBastidor(grupo);
        const fotosCount = modulos.reduce((total, m) => total + (m.fotos_count || 0), 0);
        const fotosWarning = fotosCount > 0
            ? ` También se eliminarán ${fotosCount} foto${fotosCount === 1 ? '' : 's'}.`
            : '';
        const confirmed = confirm(
            `Eliminar definitivamente ${this.grupoEtiqueta(grupo)} y sus ` +
            `${modulos.length} módulo${modulos.length === 1 ? '' : 's'}? ` +
            'Se quitarán sus imágenes y sus asignaciones de las mesas.' +
            fotosWarning + ' Esta acción no se puede deshacer.'
        );
        if (!confirmed) return;

        this.movingModulo = true;
        this.api.deleteBastidor(grupo.id, true).subscribe({
            next: () => {
                this.movingModulo = false;
                this.loadData();
            },
            error: (err: any) => {
                console.error('Error eliminando bastidor', err);
                this.movingModulo = false;
                alert(err?.error?.detail || 'No se pudo eliminar el bastidor.');
                this.loadData();
            }
        });
    }

    onHojasIncidenciasCambio(hojas: HojaIncidencias[]): void {
        if (!this.proyecto) return;
        this.proyecto.hojas_incidencias_count = hojas.length;
        this.proyecto.hojas_incidencias_ultima = hojas[0]?.subido_at ?? null;
    }

    /** Los que se pueden borrar ahora: los mismos que tienen su papelera. */
    bastidoresBorrables(): GrupoBastidor[] {
        return this.grupos.filter(grupo => this.puedeEliminarBastidor(grupo));
    }

    eliminarTodosLosBastidores(): void {
        const proyectoId = this.proyecto?.id ?? this.proyectoId;
        const borrables = this.bastidoresBorrables();
        if (this.movingModulo || !proyectoId || borrables.length === 0) return;
        const modulos = borrables.flatMap(grupo => this.modulosDeBastidor(grupo));
        const fotosCount = modulos.reduce((total, m) => total + (m.fotos_count || 0), 0);
        const quedan = this.grupos.filter(grupo => !grupo.es_division).length - borrables.length;
        const plural = (n: number, uno: string, varios: string) => `${n} ${n === 1 ? uno : varios}`;
        const confirmed = confirm(
            `¿Eliminar definitivamente ${plural(borrables.length, 'bastidor', 'bastidores')} y sus ` +
            `${plural(modulos.length, 'módulo', 'módulos')}? ` +
            'Se quitarán sus imágenes y sus asignaciones de las mesas.' +
            (fotosCount > 0 ? ` También se eliminarán ${plural(fotosCount, 'foto', 'fotos')}.` : '') +
            (quedan === 1 ? ' Se queda 1 bastidor que ya tiene fabricación.' : '') +
            (quedan > 1 ? ` Se quedan ${quedan} bastidores que ya tienen fabricación.` : '') +
            ' Esta acción no se puede deshacer.'
        );
        if (!confirmed) return;

        this.movingModulo = true;
        this.api.deleteTodosBastidores(proyectoId, true).subscribe({
            next: () => {
                this.movingModulo = false;
                this.loadData();
            },
            error: (err: any) => {
                console.error('Error eliminando los bastidores', err);
                this.movingModulo = false;
                alert(err?.error?.detail || 'No se pudieron eliminar los bastidores.');
                this.loadData();
            }
        });
    }

    downloadFotosZip(scope: 'modulo' | 'proyecto'): void {
        this.downloadingZip = true;
        let params: { modulo?: number; proyecto?: number } = {};

        if (scope === 'modulo' && this.fotosTarget) {
            params.modulo = this.fotosTarget.id;
        } else if (scope === 'proyecto' && this.proyectoId) {
            params.proyecto = this.proyectoId;
        }

        this.api.downloadFotosZip(params).subscribe({
            next: (blob) => {
                const url = window.URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = `fotos_${scope}.zip`;
                a.click();
                window.URL.revokeObjectURL(url);
                this.downloadingZip = false;
                this.cdr.detectChanges();
            },
            error: (err) => {
                console.error('Error downloading ZIP', err);
                this.downloadingZip = false;
                alert('Error descargando fotos');
                this.cdr.detectChanges();
            }
        });
    }

    getColorHex(code: string): string {
        const map: Record<string, string> = {
            y: '#eab308',  // yellow
            g: '#22c55e',  // green
            c: '#06b6d4',  // cyan
            v: '#8b5cf6',  // violet
            m: '#ec4899',  // magenta
            o: '#f97316',  // orange
        };
        return map[code] || '#9ca3af';
    }

    getColorLabel(code: string): string {
        const map: Record<string, string> = {
            y: 'Yellow', g: 'Green', c: 'Cyan',
            v: 'Violet', m: 'Magenta', o: 'Orange'
        };
        return map[code] || code;
    }
}
