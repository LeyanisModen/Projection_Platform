import { Injectable } from '@angular/core';
import { HttpClient, HttpHeaders, HttpResponse } from '@angular/common/http';
import { EMPTY, Observable, expand, map, reduce, tap } from 'rxjs';
import { PausaActiva } from '../shared/pausa';

// =============================================================================
// INTERFACES
// =============================================================================

// DRF paginated response wrapper
interface PagedResponse<T> {
    count: number;
    next: string | null;
    previous: string | null;
    results: T[];
}


export interface User {
    id: number;
    url: string;
    username: string;
    first_name: string;
    last_name: string;
    email: string;
    groups: any[];
    telefono?: string;
    direccion?: string;
    coordinador?: string;
    password_texto_plano?: string;
    bastidor_longitud_cm?: number;
    contactos?: FerrallaContacto[];
    direcciones?: FerrallaDireccion[];
}

export interface FerrallaContacto {
    id?: number;
    nombre: string;
    cargo?: string;
    telefono?: string;
    email?: string;
    orden?: number;
}

export interface FerrallaDireccion {
    id?: number;
    nombre: string;
    direccion: string;
    orden?: number;
}


export type EstrategiaBastidor = 'SECUENCIAL' | 'AISLAR_CENTRAL_GIRADO';
export type TipoModulo = '' | 'CENTRAL' | 'CENTRAL_GIRADO' | 'LADO_LARGO' | 'LADO_CORTO' | 'ESQUINA';
export type ModuloFase = 'INFERIOR' | 'SUPERIOR';

export interface PlanificacionProyecto {
    modulos_pendientes: number;
    /** Modulos ya subidos al proyecto. */
    modulos_subidos?: number;
    /** Total previsto del proyecto cuando se suben por tandas. */
    modulos_previstos?: number | null;
    dias_disponibles: number | null;
    modulos_por_dia: number | null;
    estado: 'COMPLETADO' | 'SIN_FECHA' | 'SIN_MODULOS' | 'SIN_FERRALLA' | 'VENCIDO' | 'SIN_DIAS' | 'PLANIFICADO' | 'ARCHIVADO';
    fecha_calculo: string;
    dias_produccion: string[];
    /** Plan de la ferralla: lo que exigen los montajes, por tramos. */
    /** Ritmo necesario hoy (modulos por dia laborable del tramo en curso). */
    ritmo_ferralla?: number | null;
    /** Tramos de la ferralla: hasta que montaje y a que ritmo. */
    tramos_ferralla?: Array<{ hasta: string; ritmo: number }>;
    /** Forjado cuyo montaje marca el ritmo de hoy. */
    manda_nombre?: string | null;
    /** Forjados en la cola de las lineas por delante de otro que monta antes. */
    cola_fuera_de_orden?: string[];
    /** Tramo del proyecto y su ritmo. */
    tramo?: number | null;
    ritmo_tramo?: number | null;
    tramo_hasta?: string | null;
    cierra_tramo?: boolean;
    fabricacion_inicio?: string | null;
    fabricacion_fin?: string | null;
    /** Ultimo dia de fabricacion: el laborable anterior al montaje. */
    ultimo_dia?: string | null;
    /** Holgura: dias laborables entre terminarlo y su ultimo dia. */
    margen_dias?: number | null;
    modulos_hoy?: number;
    modulos_semana?: number;
}
/** Documento de confirmación adjunto a un paso (correo de aprobación, PDF...). */
export interface ProjectCheckAttachment {
    id: number; nombre_original: string; tamano: number; url: string | null;
    subido_at: string; subido_por: string | null;
}
/** Un paso de la lista de control de un proyecto concreto. */
export interface ProjectCheck {
    id: number; titulo: string; orden: number;
    origen: 'PLANTILLA' | 'MANUAL';
    /** Paso de la lista maestra del que es copia (null en los propios del proyecto). */
    definicion: number | null;
    /** Qué necesita el paso; decide qué controles muestra su fila. */
    requiere_fecha: boolean; requiere_documento: boolean;
    fecha_limite: string | null;
    /** Plazo relativo al montaje (D − días); la fecha se recalcula si cambia D. */
    dias_antes_montaje: number | null;
    /** Sin este paso el proyecto no entra en producción (no se ofrece en Gestionar). */
    bloquea_produccion: boolean;
    /** Ids de los pasos que deben completarse antes; títulos de los que aún faltan. */
    requisitos: number[]; requisitos_pendientes: string[];
    completado: boolean;
    completado_at: string | null; completado_por: string | null;
    creado_at: string;
    adjuntos: ProjectCheckAttachment[];
}
/** Paso de la lista maestra (pantalla «Lista de control»); siembra los proyectos nuevos. */
/** Un paso de la lista de control de un proyecto, tal como lo ve el listado de la oficina. */
export interface ProyectoCheckResumen {
    id: number;
    /** Paso de la lista maestra del que es copia (null en los propios del proyecto). */
    definicion: number | null;
    titulo: string;
    orden: number;
    completado: boolean;
    fecha_limite: string | null;
    completado_at: string | null;
}

export interface CheckDefinition {
    id: number; titulo: string; orden: number;
    requiere_fecha: boolean; requiere_documento: boolean;
    dias_antes_montaje: number | null;
    bloquea_produccion: boolean;
    requisitos: number[];
}
/** Paso con fecha límite, tal como lo consume el calendario. */
export interface CheckDeadline {
    id: number; proyecto: number; proyecto_nombre: string; titulo: string;
    fecha_limite: string; completado: boolean;
    /** Dia en el calendario: el de su fecha o, si se completo antes, el dia en que se hizo. */
    fecha?: string;
    /** Pasos previos sin completar: hasta entonces no se puede marcar. */
    requisitos_pendientes?: string[];
    requiere_documento?: boolean;
    documentos?: number;
}
export type NewProjectCheck = Pick<ProjectCheck, 'titulo'> & Partial<Pick<ProjectCheck, 'requiere_fecha' | 'requiere_documento' | 'fecha_limite'>>;
export interface OfficeWorker { id: number; nombre: string; activo: boolean; color: string; }
/** Donde va un forjado en su edificio, de abajo arriba. */
export type PlantaTipo = 'SOTANO' | 'SEMISOTANO' | 'BAJA' | 'ENTREPLANTA' | 'PLANTA' | 'CUBIERTA' | 'CASETON';
/** Edificio: agrupa sus forjados (proyectos). Es de una sola ferralla. */
export interface Edificio {
    id: number; nombre: string; usuario: number | null; forjados: number;
    /** Bastidores que caben en la parcela de la obra (Planificacion 2); null: sin parcela. */
    parcela_bastidores?: number | null;
}

/** Una pastilla (forjado) de una planta en el editor de edificios. */
export interface PastillaEdificio {
    id: number | null;
    nombre: string;
    /** Dias laborables desde la pastilla anterior de su planta (la primera, 0). */
    dias: number;
    /** Lo que se da de ella: sus metros cuadrados o sus modulos. */
    metros?: number | null;
    proyecto?: string;
    fecha?: string | null;
    fecha_ferralla?: string | null;
    modulos?: number | null;
    modulos_subidos?: number;
    en_estudio?: boolean;
}

/** Una planta en el editor de edificios. */
export interface PlantaEdificio {
    tipo: string | null;
    numero: number | null;
    etiqueta?: string;
    nombre?: string;
    /** Lo que pone la planta en el nombre de sus proyectos (EDIFICIO_<codigo>). */
    codigo?: string;
    metros: number | null;
    /** Dias laborables desde la primera pastilla de la planta anterior (la primera, 0). */
    dias: number;
    pastillas: PastillaEdificio[];
}

/** Un edificio en el editor: nombre, inicio y plantas. */
export interface EdificioPlantas {
    id: number | null;
    nombre: string;
    usuario: number | null;
    parcela_bastidores: number | null;
    fecha_inicio: string | null;
    /** Todo en estudio (o nuevo): se puede borrar entero. */
    en_estudio: boolean;
    /** Cada forjado se da por su superficie o por sus modulos. */
    medida?: 'metros' | 'modulos';
    plantas: PlantaEdificio[];
    metros_por_modulo?: number;
}
export interface CalendarEvent {
    id: number; titulo: string; tipo: 'EVENTO' | 'VACACIONES' | 'FESTIVO';
    inicio: string; fin: string; proyecto: number | null; trabajadores: number[]; notas: string;
    /** Solo festivos: ferralla a la que aplica; null, a todas. */
    ferralla?: number | null; ferralla_nombre?: string | null;
}

export interface Proyecto {
    id: number;
    url: string;
    nombre: string;
    fecha_montaje?: string | null;
    /** Fecha de entrega en obra de la ferralla: suya, aparte de la de Moden. Sin ella el proyecto no entra en mesa. */
    fecha_montaje_obra?: string | null;
    /** Si la ferralla la cambia, el admin ve cual era y cuando. */
    fecha_montaje_obra_anterior?: string | null;
    fecha_montaje_obra_cambiada_at?: string | null;
    /** Un proyecto nuevo espera en notificaciones hasta que la ferralla lo acepta. */
    aceptado_por_ferralla_at?: string | null;
    /** Fantasma: Moden lo simula en la planificacion; la ferralla no lo ve hasta pasarlo a real. */
    fantasma?: boolean;
    /** La oficina lo marca en el calendario cuando el montaje ya se hizo. */
    montaje_realizado_at?: string | null;
    planificacion?: PlanificacionProyecto;
    modulos_previstos?: number | null;
    /** Archivado: ficheros descargados y borrados; sus datos siguen en estadísticas. */
    archivado_at?: string | null;
    archivado_por_nombre?: string | null;
    usuario: string | null;
    usuario_nombre?: string | null;
    edificio?: number | null;
    edificio_nombre?: string | null;
    planta_tipo?: PlantaTipo | null;
    planta_numero?: number | null;
    /** S2, SS, PB, M, P3, C... */
    planta_etiqueta?: string | null;
    /** De abajo arriba: sotanos, semisotano, baja, entreplanta, plantas, cubierta, casetones. */
    orden_planta?: number;
    bastidor_longitud_cm: number;
    peso_maximo_grua_kg: number | null;
    datos_tecnicos_importados: boolean;
    datos_tecnicos_archivo?: string | null;
    datos_tecnicos_actualizados_at?: string | null;
    plano_archivo?: string | null;
    /** La base técnica trae la losa y los encajes de los módulos: se puede dibujar el plano. */
    plano_disponible?: boolean;
    /** Excel de despiece; su pestaña ELEMENTOS SUELTOS llena el modal de elementos sueltos. */
    despiece_archivo?: string | null;
    /** Excel de elementos sueltos que se subia aparte antes del despiece; ya no se sube. */
    elementos_sueltos_archivo?: string | null;
    /** A prueba: etiquetas de los modulos que ha subido Moden (sin ellas, las genera la aplicacion). */
    etiquetas_archivo?: string | null;
    /** A prueba: Excel del resumen de kilos de los modulos, que la ferralla ve en su tarjeta. */
    resumen_kilos_archivo?: string | null;
    /** Hay de donde sacar los elementos sueltos: despiece en Excel o el Excel aparte de antes. */
    elementos_sueltos_disponible?: boolean;
    /** Kilos de los elementos sueltos, de la base tecnica; null mientras no los trae. */
    peso_elementos_sueltos_kg?: string | null;
    estrategia_bastidor: EstrategiaBastidor;
    grupos_count?: number;
    modulos_count?: number;
    modulos_completados?: number;
    modulos_completados_hoy?: number;
    checks_total?: number;
    checks_completados?: number;
    checks_bloqueantes_pendientes?: number;
    /** Los pasos de la lista de control en su orden (solo para la oficina). */
    checks_resumen?: ProyectoCheckResumen[] | null;
    /** Validaciones bloqueantes sin completar: el cliente no puede fabricarlo aún. */
    produccion_bloqueada?: boolean;
    /** Hojas de incidencias escaneadas (PDF) que ha subido la ferralla o Moden. */
    hojas_incidencias_count?: number;
    hojas_incidencias_ultima?: string | null;
}

/** Un camion de un forjado: sale ese dia con sus bastidores (en orden de bastidor). */
export interface Camion {
    orden?: number;
    /** El dia que sale: el fijo o el que le toca en el reparto (null sin montaje). */
    fecha: string | null;
    /** Movido a mano: no sigue el reparto de los dias de envio. */
    fecha_fija?: boolean;
    bastidores: number;
    enviado: boolean;
    enviado_at?: string | null;
    /** No esta guardado: lo que queda del forjado, en el reparto. */
    por_defecto?: boolean;
}

/** Cuando salen los camiones de un forjado con los que saca la ferralla al dia. */
export interface EnvioForjado {
    camiones: number;
    bastidores: number;
    desde: string | null;
    hasta: string | null;
    /** Dias laborables del primero al ultimo. */
    dias: number;
    /** Los que ha elegido Moden en Planificacion; null: los justos. */
    dias_elegidos: number | null;
    /** Los que hacen falta con los camiones al dia de la ferralla. */
    dias_minimos: number;
    /** Cada dia que sale alguno, cuantos. */
    salidas?: Array<{ fecha: string; camiones: number }>;
}

export interface CamionesProyecto {
    bastidores: number;
    /** Sin bastidores calculados (o con modulos por subir): a la media de la ferralla. */
    bastidores_estimados: boolean;
    /** Ninguno sale despues. */
    montaje?: string | null;
    /** Dia laborable antes del montaje: el ultimo en que salen por defecto. */
    salida: string | null;
    por_defecto: boolean;
    /** Los guardados llevan mas bastidores de los que tiene ahora el forjado. */
    sobran: number;
    camiones_por_dia: number;
    envio: EnvioForjado;
    camiones: Camion[];
}

/** Los camiones de un forjado por montar en la ventana «Camiones» de la Planificacion 2. */
export interface CamionesForjado extends CamionesProyecto {
    id: number;
    nombre: string;
    fantasma: boolean;
}

/** PDF escaneado de las hojas que firma el supervisor al terminar los módulos. */
export interface HojaIncidencias {
    id: number;
    nombre: string;
    tamano: number;
    /** Ruta relativa /media/...: va por el mismo origen con la cookie de /media/. */
    url: string | null;
    subido_at: string;
    subido_por: string | null;
    de_moden: boolean;
    puede_borrar: boolean;
}

export interface GrupoBastidorModulo {
    id: number;
    nombre: string;
    ancho_cm: string | null;
    tipo_modulo: TipoModulo;
    estado: 'PENDIENTE' | 'EN_PROGRESO' | 'COMPLETADO' | 'CERRADO';
    estado_operativo?: 'PENDIENTE' | 'EN_PROGRESO' | 'COMPLETADO' | 'CERRADO';
    inferior_hecho: boolean;
    superior_hecho: boolean;
    completado_at: string | null;
    inferior_en_curso?: boolean;
    superior_en_curso?: boolean;
    cerrado: boolean;
    fotos_count: number;
    tiene_sd: boolean;
    movible?: boolean;
    motivo_bloqueo?: string | null;
}

/**
 * Motivo que da la ferralla para cambiar un orden que fija Moden: el de los
 * bastidores de un proyecto o el de la cola de su mesa superior (orden manual).
 */
export interface IncidenciaOrden {
    id: number;
    tipo: 'BASTIDORES' | 'SUPERIOR';
    /** En las de superior, el proyecto que se fabricaba al contarla. */
    proyecto: number | null;
    grupo_mesas: number | null;
    grupo_mesas_nombre: string | null;
    texto: string;
    creada_at: string;
    usuario: string | null;
    /** Movimientos hechos con esta incidencia. */
    cambios: number;
}

export interface GrupoBastidor {
    id: number;
    proyecto: number;
    indice: number;
    nombre: string;
    /** Letra de la parte de fabricacion (B, C...); vacio en el bastidor raiz. */
    sufijo?: string;
    dividido_de?: number | null;
    /** Nombre visible calculado por el backend: 'Bastidor 2', 'Bastidor 2B'... */
    etiqueta?: string;
    es_division?: boolean;
    /** Raiz que tiene partes de fabricacion. */
    dividido?: boolean;
    /** Mesa inferior a la que la ferralla ha llevado el bastidor (null: la decide el planificador). */
    mesa_preferida?: number | null;
    /** Mesa inferior donde se fabrica o se fabrico; null si aun no ha pasado por ninguna. */
    mesa_actual?: number | null;
    /** Mesa inferior que le daria el reparto de Moden si el proyecto entrara ahora en la linea. */
    mesa_prevista?: number | null;
    /** Si al entrar en la linea este ultimo bastidor se dividira entre las mesas: cada parte, la raiz primero. */
    division_prevista?: Array<{ mesa: number; modulos: number[]; etiqueta: string }> | null;
    /** Apartado de las mesas (sin acero cortado, etc.) hasta que se suelte. */
    en_espera?: boolean;
    created_at: string;
    modulos: GrupoBastidorModulo[];
    longitud_total_cm: number;
    capacidad_cm: number;
    peso_total_kg: number;
    capacidad_peso_kg: number | null;
    peso_desconocido: boolean;
    overflow_longitud: boolean;
    overflow_peso: boolean;
    overflow: boolean;
}

export interface Modulo {
    id: number;
    url: string;
    nombre: string;
    ancho_cm: string | null;
    tipo_modulo: TipoModulo;
    proyecto: string;
    grupo_bastidor: number | null;
    inferior_hecho: boolean;
    superior_hecho: boolean;
    estado: 'PENDIENTE' | 'EN_PROGRESO' | 'COMPLETADO' | 'CERRADO';
    estado_operativo?: 'PENDIENTE' | 'EN_PROGRESO' | 'COMPLETADO' | 'CERRADO';
    completado_at: string | null;
    inferior_completado_at?: string | null;
    superior_completado_at?: string | null;
    cerrado: boolean;
    cerrado_at: string | null;
    cerrado_by: string | null;
    codigos_color: string;
    fotos_count: number;
    detalles_fase: DetalleModuloFase[];
}

export interface DetalleModuloFase {
    id: number;
    modulo: number;
    fase: 'INFERIOR' | 'SUPERIOR';
    espesor_cm: string | null;
    peso_malla_inicial_kg: string | null;
    peso_malla_final_kg: string | null;
    desperdicio_kg: string | null;
    cantidad_cortes: number | null;
    cantidad_refuerzos: number | null;
    peso_refuerzos_kg: string | null;
    cantidad_zunchos: number | null;
    peso_zunchos_kg: string | null;
    cantidad_separadores: number | null;
    peso_separadores_kg: string | null;
    cantidad_punzos: number | null;
    peso_punzos_kg: string | null;
    dificultad_fabricacion: string | null;
    observaciones: string | null;
    capacidad_bastidor: number | null;
    peso_total_kg: string | null;
    created_at: string;
    updated_at: string;
}

export interface FotoFabricacion {
    id: number;
    modulo: number;
    modulo_nombre: string;
    proyecto_id: number | null;
    mesa: number | null;
    mesa_nombre: string | null;
    fase: 'INFERIOR' | 'SUPERIOR';
    fase_label: string;
    paso: number;
    imagen_referencia: number | null;
    url: string;
    capturada_at: string;
    filename_original: string | null;
    file_size: number | null;
}

export interface TechnicalImportStats {
    processed: number;
    created: number;
    updated: number;
    skipped: number;
    grupos_bastidor?: number;
    base_actualizada?: boolean;
    errors: string[];
}

export interface Imagen {
    id: number;
    url: string;
    src: string;
    /** Imagen del mismo paso para el monitor; sin ella el monitor usa la del player. */
    url_monitor?: string | null;
    monitor_nombre?: string | null;
    nombre: string;
    archivo_nombre: string;
    modulo: string;
    fase: 'INFERIOR' | 'SUPERIOR';
    orden: number;
    version: number;
    status: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED';
    activo: boolean;
    checksum?: string | null;
}

export interface Mesa {
    id: number;
    url: string;
    nombre: string;
    usuario: string;
    grupo: number | null;
    tipo: MesaTipo;
    indice: number;
    activa: boolean;
    imagen_actual: string | null;
    imagen: Imagen | null;
    ultima_actualizacion: string;
    locked: boolean;
    blackout: boolean;
    last_seen: string | null;
    is_linked: boolean;
    capture_service_online?: boolean | null;
    camera_sharpness?: 'ok' | 'warning' | 'blurry' | 'unknown' | null;
    /** Pausa de Moden: la mesa no avanza y la ferralla no la puede quitar. */
    pausa?: PausaActiva | null;
}

export interface ModuloQueue {
    id: number;
    proyecto: string;
    created_at: string;
    created_by: string | null;
    activa: boolean;
}

export interface ModuloQueueItem {
    id: number;
    queue: string;
    modulo: string;
    modulo_nombre: string;
    position: number;
    added_by: string | null;
    created_at: string;
}

export interface MesaQueueItem {
    id: number;
    mesa: number;
    mesa_nombre: string;
    modulo: number;
    modulo_nombre: string;
    modulo_proyecto_id?: number;
    modulo_proyecto_nombre?: string;
    fase: 'INFERIOR' | 'SUPERIOR';
    imagen?: number;
    imagen_url?: string;
    position: number;
    plan_group_index?: number | null;
    grupo_bastidor_indice?: number | null;
    grupo_bastidor_nombre?: string | null;
    grupo_bastidor_sufijo?: string | null;
    status: 'EN_COLA' | 'MOSTRANDO' | 'HECHO';
    dificultad?: number | null;
    current_image_index: number;
    imagenes_total: number;
    assigned_by: string | null;
    assigned_at: string;
    done_by: string | null;
    done_at: string | null;
}

export type MesaTipo = 'INFERIOR' | 'SUPERIOR';

export interface GrupoMesaResumen {
    id: number;
    nombre: string;
    tipo: MesaTipo;
    indice: number;
    activa: boolean;
    is_linked: boolean;
    last_seen?: string | null;
    capture_service_online?: boolean | null;
    camera_sharpness?: 'ok' | 'warning' | 'blurry' | 'unknown' | null;
    pausa?: PausaActiva | null;
}

/** Pausa de mesa de Moden, como la lista el admin (activas y programadas). */
export interface PausaMesa {
    id: number;
    mesa: number;
    /** PUNTUAL: de inicio a fin (sin fin, hasta reanudarla). DIARIA: cada día de hora_desde a hora_hasta. */
    tipo: 'PUNTUAL' | 'DIARIA';
    motivo: string;
    inicio: string;
    fin: string | null;
    hora_desde: string | null;
    hora_hasta: string | null;
    activa: boolean;
}

export interface NuevaPausaMesa {
    mesas: number[];
    tipo: PausaMesa['tipo'];
    motivo: string;
    inicio?: string | null;
    fin?: string | null;
    hora_desde?: string;
    hora_hasta?: string;
}

export type CaptureDay = 'MON' | 'TUE' | 'WED' | 'THU' | 'FRI' | 'SAT' | 'SUN';
export type CaptureConfigStatus = 'applied' | 'pending' | 'error' | 'unlinked';

export interface MesaCaptureConfig {
    id: number;
    nombre: string;
    is_linked: boolean;
    image_rotation: 0 | 90 | 180 | 270;
    revision: number;
    applied_revision: number;
    requested_at: string | null;
    applied_at: string | null;
    error: string;
    status: CaptureConfigStatus;
}

/** Jornada de un dia de trabajo. */
export interface HorarioDia {
    day: CaptureDay;
    start_time: string;
    end_time: string;
}

/** Turno de trabajo: su jornada por dia. Si acaba antes de empezar, cruza la medianoche. */
export interface TurnoConfig {
    indice?: number;
    nombre: string;
    /** Un turno a demanda (la noche) se apaga sin borrarlo. */
    activo: boolean;
    horario: HorarioDia[];
    /** Personas fijas en el turno; con ellas estadísticas saca los kilos por hora-hombre. */
    personas?: number;
}

export interface FerrallaCaptureConfig {
    user_id: number;
    /** Turnos de la ferralla; `horario` y los demas campos los resumen todos juntos. */
    turnos: TurnoConfig[];
    /** Derivados de `horario`: dias activos, inicio mas temprano y fin mas tardio. */
    active_days: CaptureDay[];
    start_time: string;
    end_time: string;
    /** Jornada por dia, solo los dias de trabajo. */
    horario: HorarioDia[];
    interval_seconds: number;
    check_times: string[];
    /** Ventana real de captura del mini-PC: la jornada mas amplia con media hora de margen. */
    capture_window?: { start_time: string; end_time: string };
    mesas: MesaCaptureConfig[];
}

export interface FerrallaCaptureConfigUpdate {
    turnos?: TurnoConfig[];
    /** Formato anterior (un unico turno). */
    horario?: HorarioDia[];
    interval_seconds: number;
    rotations: { mesa_id: number; image_rotation: 0 | 90 | 180 | 270 }[];
}

export interface GrupoMesasProyectoEntry {
    id: number;
    proyecto: number;
    proyecto_nombre: string;
    orden: number;
}

export type EstrategiaColaSuperior = 'PLANIFICADA' | 'ADAPTATIVA' | 'MANUAL';

export interface GrupoMesas {
    id: number;
    nombre: string;
    usuario: number;
    proyecto_actual: number | null;
    proyectos_cola: GrupoMesasProyectoEntry[];
    estrategia_cola_superior: EstrategiaColaSuperior;
    /** Estrategia automatica a la que volver al salir del orden manual. */
    estrategia_cola_superior_previa?: EstrategiaColaSuperior | '';
    activa: boolean;
    created_at: string;
    mesas: GrupoMesaResumen[];
}

export interface PlanMesaRef {
    id: number;
    nombre: string;
    tipo: MesaTipo;
    indice: number;
}

export interface GrupoPlanBastidor {
    group_index: number;
    target_mesa: PlanMesaRef;
    modules: string[];
}

export interface MesaQueuePayload {
    mesa_id: number;
    mesa_nombre: string;
    tipo: MesaTipo;
    indice: number;
    modulos: string[];
}

export interface GrupoPlanSummary {
    project_id: number;
    project_name: string;
    bastidor_groups: GrupoPlanBastidor[];
    queues: MesaQueuePayload[];
}

export interface PlanificarGrupoResponse {
    status: string;
    grupo: GrupoMesas;
    plan: GrupoPlanSummary;
}

export interface ProductionStatsBucket {
    fases_completadas: number;
    /** Peso real fabricado: malla recortada + refuerzos + zunchos + separadores + punzonamientos. */
    peso_total_kg?: number;
    peso_malla_inicial_kg: number;
    peso_malla_final_kg: number;
    desperdicio_kg: number;
    cantidad_cortes: number;
    cantidad_refuerzos: number;
    cantidad_zunchos: number;
    cantidad_separadores: number;
    cantidad_punzos: number;
    dificultad_total: number;
}

export interface ProductionStatsMesa extends ProductionStatsBucket {
    mesa_id: number | null;
    mesa_nombre: string;
    tipo: MesaTipo;
    indice: number;
    /** Mediana de minutos de jornada por panel hecho en esta mesa (null sin datos). */
    tiempo_mediana_min?: number | null;
    tiempo_paneles?: number;
    tiempo_medidos?: number;
    /** Horas en que la mesa da señales dentro del turno del período, y horas de turno sin ellas. */
    horas_trabajo?: number;
    horas_muertas?: number;
    /** Veces que la mesa paró y volvió a arrancar dentro del turno. */
    paradas?: number;
    /** true si la mesa no tiene registro de eventos: el trabajo sale de fotos y fases hechas. */
    estimado?: boolean;
    /** Minutos de trabajo de la mesa por panel hecho (null sin paneles). */
    min_trabajo_por_panel?: number | null;
}

/** Tiempo por panel: medido desde el registro de la mesa o aproximado entre paneles hechos. */
export interface TiempoFabricacion {
    mediana_min: number | null;
    media_min: number | null;
    paneles: number;
    medidos: number;
    /** Mediana de lo que los paneles medidos estuvieron parados en la mesa (null sin medidos). */
    parado_min?: number | null;
}

/** Mediana de minutos por panel hecho en el dia u hora (null sin paneles). */
export interface ProductionStatsTiempos {
    tiempo_inferior_min?: number | null;
    tiempo_superior_min?: number | null;
    tiempo_inferior_paneles?: number;
    tiempo_superior_paneles?: number;
}

/** Horas muertas de un periodo por causa, deducidas de las señales de las mesas. */
export interface ProductionStatsCausas {
    sin_registro: number;
    empezo_tarde: number;
    acabo_pronto: number;
    paradas: number;
}

/** Trabajo y tiempo muerto de un dia: horas de turno, de trabajo (señales de las mesas) y muertas. */
export interface ProductionStatsActividadDia {
    horas_turno?: number;
    horas_trabajo?: number;
    horas_muertas?: number;
    /** Trabajo fuera de las horas de turno, ya sumado en horas_trabajo. */
    horas_fuera_turno?: number;
    /** Ninguna señal en todo el turno: el tiempo muerto es "sin registro". */
    sin_registro?: boolean;
    /** Sin registro de eventos en algún turno: el trabajo sale de fotos y fases hechas. */
    estimado?: boolean;
    /** Primera y última señal dentro del turno (ISO). */
    abre?: string | null;
    cierra?: string | null;
    causas?: ProductionStatsCausas;
}

export interface ProductionStatsDay extends ProductionStatsBucket, ProductionStatsTiempos, ProductionStatsActividadDia {
    fecha: string;
    modulos_completados: number;
}

export interface ProductionStatsHour extends ProductionStatsBucket, ProductionStatsTiempos {
    hora: string;
    modulos_completados: number;
    /** Minutos de turno, de trabajo y muertos de esa hora (solo las horas con turno o trabajo). */
    minutos_turno?: number;
    minutos_trabajo?: number;
    minutos_muertos?: number;
}

/** Una fase de un modulo terminado: donde, cuando, cuanto tardo y cuanto pesa. */
export interface ProductionStatsModuloFase {
    mesa_nombre: string | null;
    done_at: string | null;
    minutos: number | null;
    /** true si el tiempo sale del registro de la mesa; false si es aproximado. */
    medido: boolean;
    /** Minutos trabajados sin pasar diapositiva (huecos de 20 a 90 min), ya dentro de `minutos`. */
    sin_pulsar_min?: number | null;
    /** Lo que la fase estuvo parada en la mesa (solo si se midió): total, en turno y fuera de turno. */
    parado_min?: number | null;
    parado_turno_min?: number | null;
    parado_fuera_min?: number | null;
    /** Pasó más de 8 h seguidas parada en la mesa (de un día para otro). */
    pernocto?: boolean | null;
    /** Peso total de la fase. */
    peso_kg: number | null;
    /** Solo la malla recortada. */
    malla_kg?: number | null;
    desperdicio_kg: number | null;
    cortes: number;
    refuerzos: number;
    dificultad: number;
}

export interface ProductionStatsModulo {
    id: number;
    nombre: string;
    proyecto_id: number;
    proyecto_nombre: string;
    grupo: string | null;
    completado_at: string;
    /** Turno en el que se termino (null fuera de turno). */
    turno?: string | null;
    inferior: ProductionStatsModuloFase | null;
    superior: ProductionStatsModuloFase | null;
    minutos: number | null;
    peso_kg: number;
    malla_kg?: number;
    desperdicio_kg: number;
    dificultad: number;
}

export type ElementosSueltosCelda = string | number | null;

/** Un bloque del Excel: titulo de una celda, su cabecera, sus filas y su fila de TOTAL. */
export interface ElementosSueltosSeccion {
    titulo: string | null;
    /** Si el titulo dice PRE-MODULOS o POST-MODULOS. */
    momento: 'antes' | 'despues' | null;
    columnas: string[];
    filas: ElementosSueltosCelda[][];
    totales: ElementosSueltosCelda[][];
    total_filas: number;
    /** Solo viajan las primeras filas; el resto esta en el Excel. */
    recortado: boolean;
}

export interface ElementosSueltosHoja {
    nombre: string;
    /** Titulos sueltos que no abren ningun bloque. */
    notas: string[];
    secciones: ElementosSueltosSeccion[];
}

export interface ElementosSueltos {
    nombre_archivo: string;
    url: string;
    /** false con un .xls antiguo o un fichero que no se puede leer: queda la descarga. */
    previsualizable: boolean;
    motivo: string | null;
    hojas: ElementosSueltosHoja[];
}

/** Punto del plano en metros, desde la esquina de arriba a la izquierda. */
export type PlanoPunto = [number, number];

export interface PlanoModulo {
    nombre: string;
    x: number;
    y: number;
    ancho: number;
    alto: number;
    /** null: pieza del encaje que no es un módulo del proyecto. */
    estado: 'pendiente' | 'en_curso' | 'terminado' | null;
    /** Segundo superior (SD) de este módulo: se hace con su superior. */
    sd_de: string | null;
    inferior_hecho: boolean;
    superior_hecho: boolean;
    bastidor: number | null;
}

export interface PlanoBastidor {
    id: number;
    indice: number;
    etiqueta: string;
    modulos: number;
    terminados: number;
    terminado: boolean;
}

export interface PlanoProyectoDatos {
    ancho: number;
    alto: number;
    canto_losa_cm: number | null;
    contorno: PlanoPunto[];
    huecos: PlanoPunto[][];
    huecos_circulares: { x: number; y: number; r: number }[];
    pilares: { nombre: string; puntos: PlanoPunto[] }[];
    modulos: PlanoModulo[];
    bastidores: PlanoBastidor[];
}

/** Modulos que faltan por subir hasta los previstos, a su peso medio. */
export interface PlanificacionPrevistos {
    modulos: number;
    /** kg por modulo; null si la ferralla aun no tiene ningun modulo pesado. */
    peso_medio: number | null;
    /** De donde sale el peso medio: el propio proyecto, su edificio o toda la ferralla. */
    de: 'proyecto' | 'edificio' | 'ferralla' | null;
    kg: number | null;
}

export interface PlanificacionTarjeta {
    id: number;
    nombre: string;
    planta_etiqueta: string | null;
    /** Id del edificio: la pagina pone una columna por edificio. */
    edificio: number | null;
    edificio_nombre: string | null;
    fecha_entrega: string | null;
    /** Sin la fecha de la ferralla: la orientativa hablada en fase de proyecto. */
    entrega_orientativa: boolean;
    modulos_total: number;
    modulos_completados: number;
    estado: string;
    kilos: {
        /** Los de los modulos subidos; null: aun sin modulos subidos. */
        modulos: number | null;
        modulos_subidos: number;
        fabricado: number;
        desperdicio: number;
        /** null: la base tecnica aun no trae los elementos sueltos. */
        sueltos: number | null;
        /** null: no falta ningun modulo por subir. */
        previstos: PlanificacionPrevistos | null;
        /** Lo que va a obra (el desperdicio no): modulos subidos y sueltos, y lo previsto. */
        confirmado: number | null;
        previsto: number | null;
        /** null: aun no se sabe nada de sus kilos. */
        total: number | null;
    };
}

export interface PlanificacionEntrega {
    proyecto: number;
    nombre: string;
    fecha: string;
    orientativa: boolean;
    modulos_pendientes: number;
}

export interface PlanificacionResponse {
    ferrallas: Array<{ id: number; nombre: string }> | null;
    ferralla: { id: number; nombre: string } | null;
    desde?: string;
    hasta?: string;
    /** Dias laborables de la ventana con los modulos al dia que exigen las entregas. */
    dias?: Array<{ fecha: string; modulos: number }>;
    festivos?: string[];
    tramos?: Array<{ desde: string; hasta: string; ritmo: number }>;
    entregas?: PlanificacionEntrega[];
    proyectos?: PlanificacionTarjeta[];
}

/** Bastidores que caben en el patio de una ferralla a partir de una fecha. */
export interface AcopioCapacidad {
    desde: string;
    bastidores: number;
}

/** Un dia en que, para llegar al montaje, hacen falta mas bastidores de los que caben. */
export interface AcopioExceso {
    fecha: string;
    bastidores: number;
}

/** Un proyecto en la planificacion de Moden: la tarjeta de la ferralla y si es fantasma. */
export interface PlanificacionModenProyecto extends PlanificacionTarjeta {
    fantasma: boolean;
    /** En estudio y apartado de la planificacion con el ojo: sale en la lista pero no cuenta. */
    oculto?: boolean;
    /** Real, pero la ferralla aun no lo ha aceptado. */
    pendiente_aceptar: boolean;
    modulos_pendientes: number;
    /** Cuando se fabrica con lo que esta en estudio (null: hecho, sin modulos o sin fecha). */
    fabricacion_inicio?: string | null;
    fabricacion_fin?: string | null;
    envio?: EnvioForjado | null;
}

/** Un forjado que no llega a sus camiones con el patio y lo que fabrica la ferralla al dia. */
export interface NoLlega {
    proyecto: number;
    nombre: string;
    fantasma: boolean;
    montaje: string | null;
    /** Su primer camion que no llega. */
    fecha: string;
    /** Modulos que le faltan entre todos sus camiones. */
    faltan: number;
}

/** La parcela de un edificio en la Planificacion 2: lo que cabe, lo mas que espera y los dias llena. */
export interface ParcelaEdificio {
    edificio: number;
    nombre: string;
    parcela: number;
    maximo: number;
    llena: string[];
}

/** Un dia en que salen mas camiones de los que saca la ferralla. */
export interface SobrecargaCamiones {
    fecha: string;
    camiones: number;
}

export interface PlanificacionModenFerralla {
    ferralla: { id: number; nombre: string };
    /** Dias laborables: modulos al dia para llegar con lo real y sumando los fantasmas. */
    dias: Array<{ fecha: string; real: number; con_fantasmas: number }>;
    festivos: string[];
    entregas: Array<PlanificacionEntrega & { fantasma: boolean }>;
    proyectos: PlanificacionModenProyecto[];
    /** Camiones que saca al dia y los dias en que salen mas de los que puede, con lo real y con lo que esta en estudio. */
    camiones?: { por_dia: number; sobrecargas_real: SobrecargaCamiones[]; sobrecargas_con_fantasmas: SobrecargaCamiones[] };
    /** Pestana 2: lo que espera en la parcela de cada edificio, con lo real y con lo que esta en estudio. */
    parcelas_real?: ParcelaEdificio[];
    parcelas_con_fantasmas?: ParcelaEdificio[];
    /** Pestana 2: los edificios con algo por montar, para poner sus parcelas. */
    edificios?: Array<{ id: number; nombre: string; parcela_bastidores: number | null; en_estudio: boolean }>;
    /** Modulos que fabrica al dia como mucho (lo pone Moden); null: no se mira lo que no llega. */
    modulos_dia_max?: number | null;
    /** Con el patio y ese maximo, lo que no llega a sus camiones. */
    no_llegan_real?: NoLlega[];
    no_llegan_con_fantasmas?: NoLlega[];
    /** Pestana 1: bastidores en el patio cada dia si cada obra sale entera el dia antes de su
     *  montaje, con lo real y con lo que esta en estudio; capacidad null si no se ha dicho. */
    patio?: {
        capacidades: AcopioCapacidad[];
        dias: Array<{ fecha: string; real: number; con_fantasmas: number; capacidad: number | null }>;
    };
    /** Pestana 2, con capacidad de acopio: bastidores en el patio cada dia con lo real y con lo que esta en estudio. */
    acopio?: {
        capacidades: AcopioCapacidad[];
        excesos_real: AcopioExceso[];
        excesos_con_fantasmas: AcopioExceso[];
        /** Dias que empiezan con el patio lleno: solo se fabrica lo que sale. */
        llenos_real?: string[];
        llenos_con_fantasmas?: string[];
        dias: Array<{ fecha: string; real: number; con_fantasmas: number; capacidad: number }>;
    } | null;
    resumen: {
        /** El tramo mas apretado: lo que hay que sacar al dia ya. */
        ritmo_real: number | null;
        ritmo_con_fantasmas: number | null;
        manda_real: string | null;
        manda_con_fantasmas: string | null;
        fantasmas: number;
        /** Proyectos en estudio apartados con el ojo. */
        ocultos?: number;
        modulos_real: number;
        modulos_fantasmas: number;
        kilos_real: number;
        kilos_fantasmas: number;
        /** Hasta cuando el ritmo de hoy lo frena el patio lleno (null: no lo frena). */
        acopio_frena_real?: string | null;
        acopio_frena_con_fantasmas?: string | null;
    };
}

export interface PlanificacionModenResponse {
    desde: string;
    hasta: string;
    /** La pestana: 1, el minimo de siempre; 2, con el patio y los camiones. */
    vista?: 1 | 2;
    /** Las ferrallas para elegir y la que se ve (sin elegir, la que mas fabrico el ultimo dia). */
    opciones?: Array<{ id: number; nombre: string }>;
    elegida?: number | null;
    /** La elegida (una sola). */
    ferrallas: PlanificacionModenFerralla[];
}

/** Un turno concreto: el de mañana de hoy, de 06:00 a 16:00. */
export interface SeguimientoTurno {
    nombre: string;
    inicio: string;
    fin: string;
}

/** ``GET /api/seguimiento/``: sin ferralla elegida solo viene la lista. */
export interface SeguimientoResponse {
    ferrallas: Array<{ id: number; nombre: string }>;
    ferralla: { id: number; nombre: string } | null;
    ahora?: string;
    mesas?: number;
    /** Mesas con una señal de hace menos de 20 minutos (45 si es una foto). */
    mesas_trabajando?: number;
    mesas_en_pausa?: number;
    ultima_senal?: string | null;
    turno?: SeguimientoTurno | null;
    siguiente_turno?: SeguimientoTurno | null;
    /** Los proyectos de lo que están mostrando las mesas. */
    en_mesa?: Array<{ id: number; nombre: string; modulos: number; terminados: number; fecha_montaje: string | null }>;
}

export interface ProductionStatsResponse {
    range: {
        from: string; to: string; working_days: number; festivos?: string[];
        /** Dias del rango con sus horas de turno y el objetivo de cada uno. */
        dias?: Array<{ fecha: string; turnos: number; horas: number; objetivo?: number }>;
        /** Vista de un dia: sus horas de turno (las que tienen objetivo). */
        horas?: string[] | null;
        /** Vista de un dia con un turno elegido: ese turno entero, de una hora antes a la hora en que acaba. */
        eje?: Array<{ hora: string; inicio: string }> | null;
    };
    /** Turnos de la ferralla, para elegir uno. */
    turnos?: Array<{ indice: number; nombre: string }>;
    /** Turno elegido (null = todos). */
    turno?: number | null;
    totals: ProductionStatsBucket & {
        modulos_completados: number;
        horas_productivas: number;
        modulos_por_hora: number;
        kg_por_hora: number;
        /** Horas de jornada por las personas de cada turno, y kilos por cada una de ellas (null sin personas). */
        horas_hombre?: number;
        kg_por_hora_hombre?: number | null;
        /** Lo mismo con las horas trabajadas de verdad (sin el tiempo muerto); sin actividad no viene. */
        horas_hombre_trabajo?: number;
        kg_por_hora_hombre_trabajo?: number | null;
        /** Horas de trabajo (señales de las mesas) y muertas (turno sin trabajo) del período. */
        horas_trabajo?: number;
        horas_muertas?: number;
        /** Trabajo fuera de las horas de turno, ya sumado en horas_trabajo. */
        horas_fuera_turno?: number;
        /** Ritmos sobre las horas de trabajo, no diluidos en las de turno. */
        modulos_por_hora_trabajo?: number;
        kg_por_hora_trabajo?: number;
        /** Con un proyecto o edificio elegido: suma de la parte de cada dia dedicada a el. */
        dias_dedicados?: number;
    };
    por_mesa: ProductionStatsMesa[];
    por_dia: ProductionStatsDay[];
    por_hora?: ProductionStatsHour[] | null;
    tiempos?: { inferior: TiempoFabricacion; superior: TiempoFabricacion; modulo?: TiempoFabricacion };
    /** Horas muertas del período por causa. */
    muerto_por_causa?: ProductionStatsCausas;
    /** Criterio con el que el servidor deduce el trabajo de las señales. */
    criterio?: { version: string; umbral_min: number; umbral_fotos_min: number; sin_pulsar_min?: number };
    /** Dias de antes y de despues del rango: dan continuidad a las graficas. */
    contexto?: { anterior: ProductionStatsDay[]; siguiente: ProductionStatsDay[] };
    /** Modulos terminados en el rango, del mas reciente al mas antiguo. */
    modulos?: ProductionStatsModulo[];
    /** Presente cuando las estadisticas son de un solo proyecto. */
    proyecto?: {
        /** Un proyecto o un edificio entero (todos sus forjados). */
        tipo?: 'proyecto' | 'edificio';
        id: number;
        nombre: string;
        modulos_total: number;
        modulos_completados: number;
        fecha_montaje: string | null;
        forjados?: Array<{
            id: number; nombre: string; planta: string | null; fecha_montaje: string | null;
            modulos_total: number; modulos_completados: number; modulos_periodo: number;
            peso_kg: number; desperdicio_kg: number; archivado: boolean;
        }>;
    } | null;
    esperado: {
        /** Ritmo necesario hoy: modulos por dia laborable del tramo en curso. */
        ritmo_necesario?: number;
        modulos_esperados: number | null;
        proyectos_sin_objetivo?: number;
        /** Los que no entran en el minimo y por que (PASADA/SIN_DIAS con su fecha de montaje). */
        sin_objetivo?: Array<{
            id: number;
            nombre: string;
            motivo: 'SIN_FERRALLA' | 'SIN_MODULOS' | 'SIN_FECHA' | 'PASADA' | 'SIN_DIAS';
            fecha: string | null;
        }>;
        fecha_referencia?: string;
        /** Objetivo de cada dia laborable del rango (el ritmo de su tramo). */
        por_dia?: Record<string, number>;
    };
    planificacion?: {
        modulos_por_dia: number;
        modulos_hoy: number;
        sin_planificar: number;
        urgentes: number;
        proyectos: Array<PlanificacionProyecto & { id: number; nombre: string; fecha_montaje: string | null }>;
    };
}


import { environment } from '../../environments/environment';

// =============================================================================
// API SERVICE
// =============================================================================
@Injectable({
    providedIn: 'root'
})
export class ApiService {
    private baseUrl = environment.apiUrl;

    constructor(private http: HttpClient) { }


    // =========================================================================
    // AUTHENTICATION
    // =========================================================================
    login(credentials: { username: string, password: string }): Observable<{ token: string, is_staff: boolean, is_superuser: boolean }> {
        return this.http.post<{ token: string, is_staff: boolean, is_superuser: boolean }>(`${this.baseUrl}/token-auth/`, credentials).pipe(
            tap(response => {
                localStorage.setItem('auth_username', credentials.username);
                localStorage.setItem('is_staff', String(response.is_staff));
                localStorage.setItem('is_superuser', String(response.is_superuser));
            })
        );
    }

    logout(): void {
        localStorage.removeItem('auth_token');
        localStorage.removeItem('auth_username');
        // The backend sets a /media/ cookie with the token so <img src> can
        // authenticate; drop it too so images stop loading after logout.
        const secure = typeof location !== 'undefined' && location.protocol === 'https:' ? '; Secure' : '';
        document.cookie = `moden_auth=; Max-Age=0; path=/media/; SameSite=Lax${secure}`;
    }

    getUsername(): string | null {
        return localStorage.getItem('auth_username');
    }

    isLoggedIn(): boolean {
        return !!localStorage.getItem('auth_token');
    }

    private getHeaders(): HttpHeaders {
        const token = localStorage.getItem('auth_token');
        let headers = new HttpHeaders({
            'Content-Type': 'application/json'
        });
        if (token) {
            headers = headers.set('Authorization', `Token ${token}`);
        }
        return headers;
    }

    private getAuthHeaders(): HttpHeaders {
        const token = localStorage.getItem('auth_token');
        let headers = new HttpHeaders();
        if (token) {
            headers = headers.set('Authorization', `Token ${token}`);
        }
        return headers;
    }

    private normalizePaginationUrl(url: string): string {
        try {
            const parsed = new URL(url, 'https://pagination.local');
            const basePath = this.baseUrl.replace(/\/$/, '');
            const path = parsed.pathname.startsWith(`${basePath}/`)
                ? parsed.pathname
                : `${basePath}/${parsed.pathname.replace(/^\/+/, '')}`;
            return `${path}${parsed.search}`;
        } catch {
            return url;
        }
    }

    // =========================================================================
    // PROYECTOS (paginated)
    // =========================================================================
    getProyectos(): Observable<Proyecto[]> {
        return this.http.get<PagedResponse<Proyecto>>(`${this.baseUrl}/proyectos/`, { headers: this.getHeaders() })
            .pipe(
                expand(page => page.next ? this.http.get<PagedResponse<Proyecto>>(
                    this.normalizePaginationUrl(page.next), { headers: this.getHeaders() },
                ) : EMPTY),
                reduce((all, page) => [...all, ...page.results], [] as Proyecto[]),
            );
    }

    // --- Lista de control de un proyecto (todas las mutaciones devuelven la lista completa) ---
    getProjectChecklist(id: number): Observable<ProjectCheck[]> {
        return this.http.get<ProjectCheck[]>(`${this.baseUrl}/proyecto-checklist/${id}/`, { headers: this.getHeaders() });
    }
    addProjectCheck(projectId: number, data: NewProjectCheck): Observable<ProjectCheck[]> {
        return this.http.post<ProjectCheck[]>(`${this.baseUrl}/proyecto-checklist/${projectId}/checks/`, data, { headers: this.getHeaders() });
    }
    updateProjectCheck(projectId: number, id: number, data: Partial<Pick<ProjectCheck, 'completado' | 'titulo' | 'requiere_fecha' | 'requiere_documento' | 'fecha_limite'>>): Observable<ProjectCheck[]> {
        return this.http.patch<ProjectCheck[]>(`${this.baseUrl}/proyecto-checklist/${projectId}/checks/${id}/`, data, { headers: this.getHeaders() });
    }
    deleteProjectCheck(projectId: number, id: number): Observable<ProjectCheck[]> {
        return this.http.delete<ProjectCheck[]>(`${this.baseUrl}/proyecto-checklist/${projectId}/checks/${id}/`, { headers: this.getHeaders() });
    }
    uploadProjectCheckAttachment(projectId: number, checkId: number, file: File): Observable<ProjectCheck[]> {
        const form = new FormData();
        form.append('archivo', file, file.name);
        // Sin Content-Type fijo: el navegador pone el boundary del multipart (como updateProyectoFiles).
        return this.http.post<ProjectCheck[]>(`${this.baseUrl}/proyecto-checklist/${projectId}/checks/${checkId}/adjuntos/`, form, { headers: this.getAuthHeaders() });
    }
    deleteProjectCheckAttachment(projectId: number, checkId: number, attachmentId: number): Observable<ProjectCheck[]> {
        return this.http.delete<ProjectCheck[]>(`${this.baseUrl}/proyecto-checklist/${projectId}/checks/${checkId}/adjuntos/${attachmentId}/`, { headers: this.getHeaders() });
    }
    /** Pasos con fecha límite dentro del rango, para el calendario. */
    getCheckDeadlines(desde: string, hasta: string): Observable<CheckDeadline[]> {
        return this.http.get<CheckDeadline[]>(`${this.baseUrl}/proyecto-checklist/vencimientos/`, { headers: this.getHeaders(), params: { desde, hasta } });
    }

    // --- Lista de control maestra ---
    getCheckDefinitions(): Observable<CheckDefinition[]> {
        return this.http.get<CheckDefinition[]>(`${this.baseUrl}/check-definiciones/`, { headers: this.getHeaders() });
    }
    saveCheckDefinition(data: Partial<CheckDefinition>): Observable<CheckDefinition> {
        return data.id
            ? this.http.patch<CheckDefinition>(`${this.baseUrl}/check-definiciones/${data.id}/`, data, { headers: this.getHeaders() })
            : this.http.post<CheckDefinition>(`${this.baseUrl}/check-definiciones/`, data, { headers: this.getHeaders() });
    }
    deleteCheckDefinition(id: number): Observable<void> {
        return this.http.delete<void>(`${this.baseUrl}/check-definiciones/${id}/`, { headers: this.getHeaders() });
    }
    reorderCheckDefinitions(ids: number[]): Observable<CheckDefinition[]> {
        return this.http.post<CheckDefinition[]>(`${this.baseUrl}/check-definiciones/reorder/`, { ids }, { headers: this.getHeaders() });
    }
    getWorkers(): Observable<OfficeWorker[]> {
        return this.http.get<OfficeWorker[]>(`${this.baseUrl}/trabajadores/`, { headers: this.getHeaders() });
    }
    saveWorker(data: Partial<OfficeWorker>): Observable<OfficeWorker> {
        return data.id
            ? this.http.patch<OfficeWorker>(`${this.baseUrl}/trabajadores/${data.id}/`, data, { headers: this.getHeaders() })
            : this.http.post<OfficeWorker>(`${this.baseUrl}/trabajadores/`, data, { headers: this.getHeaders() });
    }
    getEvents(desde: string, hasta: string): Observable<CalendarEvent[]> {
        return this.http.get<CalendarEvent[]>(`${this.baseUrl}/eventos/`, { headers: this.getHeaders(), params: { desde, hasta } });
    }
    saveEvent(data: Omit<CalendarEvent, 'id'> & { id?: number }): Observable<CalendarEvent> {
        return data.id
            ? this.http.patch<CalendarEvent>(`${this.baseUrl}/eventos/${data.id}/`, data, { headers: this.getHeaders() })
            : this.http.post<CalendarEvent>(`${this.baseUrl}/eventos/`, data, { headers: this.getHeaders() });
    }
    /** Solo cambia las fechas: lo usa el arrastre del calendario. */
    moveEvent(id: number, inicio: string, fin: string): Observable<CalendarEvent> {
        return this.http.patch<CalendarEvent>(`${this.baseUrl}/eventos/${id}/`, { inicio, fin }, { headers: this.getHeaders() });
    }
    deleteEvent(id: number): Observable<void> {
        return this.http.delete<void>(`${this.baseUrl}/eventos/${id}/`, { headers: this.getHeaders() });
    }

    getProyecto(id: number): Observable<Proyecto> {
        return this.http.get<Proyecto>(`${this.baseUrl}/proyectos/${id}/`, { headers: this.getHeaders() });
    }

    /** Excel de elementos sueltos del proyecto, leido como tablas (una por hoja). */
    getCamiones(proyectoId: number): Observable<CamionesProyecto> {
        return this.http.get<CamionesProyecto>(`${this.baseUrl}/proyectos/${proyectoId}/camiones/`, { headers: this.getHeaders() });
    }

    /** Sustituye los camiones del forjado (en orden de bastidor). */
    guardarCamiones(proyectoId: number, camiones: Camion[]): Observable<CamionesProyecto> {
        return this.http.put<CamionesProyecto>(
            `${this.baseUrl}/proyectos/${proyectoId}/camiones/`,
            { camiones: camiones.map(c => ({ fecha: c.fecha, fecha_fija: !!c.fecha_fija, bastidores: c.bastidores, enviado: c.enviado })) },
            { headers: this.getHeaders() },
        );
    }

    /** Vuelve a los camiones por defecto (de 4 en 4, en el reparto de la ferralla). */
    camionesPorDefecto(proyectoId: number): Observable<CamionesProyecto> {
        return this.http.delete<CamionesProyecto>(`${this.baseUrl}/proyectos/${proyectoId}/camiones/`, { headers: this.getHeaders() });
    }

    getHojasIncidencias(proyectoId: number): Observable<HojaIncidencias[]> {
        return this.http.get<HojaIncidencias[]>(
            `${this.baseUrl}/proyectos/${proyectoId}/hojas-incidencias/`, { headers: this.getHeaders() },
        );
    }

    subirHojasIncidencias(proyectoId: number, archivos: File[]): Observable<HojaIncidencias[]> {
        const form = new FormData();
        for (const archivo of archivos) form.append('archivos', archivo, archivo.name);
        return this.http.post<HojaIncidencias[]>(
            `${this.baseUrl}/proyectos/${proyectoId}/hojas-incidencias/`, form, { headers: this.getAuthHeaders() },
        );
    }

    borrarHojaIncidencias(proyectoId: number, hojaId: number): Observable<HojaIncidencias[]> {
        return this.http.delete<HojaIncidencias[]>(
            `${this.baseUrl}/proyectos/${proyectoId}/hojas-incidencias/${hojaId}/`, { headers: this.getHeaders() },
        );
    }

    getElementosSueltos(proyectoId: number): Observable<ElementosSueltos> {
        return this.http.get<ElementosSueltos>(
            `${this.baseUrl}/proyectos/${proyectoId}/elementos-sueltos/`, { headers: this.getHeaders() },
        );
    }

    /** El Excel del resumen de kilos leido como tablas (como los elementos sueltos). */
    getResumenKilos(proyectoId: number): Observable<ElementosSueltos> {
        return this.http.get<ElementosSueltos>(
            `${this.baseUrl}/proyectos/${proyectoId}/resumen-kilos/`, { headers: this.getHeaders() },
        );
    }

    /** Las etiquetas de los modulos: las que subio Moden o el PDF que genera la aplicacion. */
    descargarEtiquetas(proyectoId: number): Observable<HttpResponse<Blob>> {
        return this.http.get(`${this.baseUrl}/proyectos/${proyectoId}/etiquetas/`, {
            headers: this.getAuthHeaders(), responseType: 'blob', observe: 'response',
        });
    }

    /** Plano de la planta desde su base técnica, con el estado de módulos y bastidores. */
    getPlanoProyecto(proyectoId: number): Observable<PlanoProyectoDatos> {
        return this.http.get<PlanoProyectoDatos>(
            `${this.baseUrl}/proyectos/${proyectoId}/plano/`, { headers: this.getHeaders() },
        );
    }

    getProyectoModulos(id: number): Observable<Modulo[]> {
        return this.http.get<Modulo[]>(`${this.baseUrl}/proyectos/${id}/modulos/`, { headers: this.getHeaders() });
    }

    getProyectoQueueItems(id: number): Observable<ModuloQueueItem[]> {
        return this.http.get<ModuloQueueItem[]>(`${this.baseUrl}/proyectos/${id}/queue_items/`, { headers: this.getHeaders() });
    }

    createProyecto(data: any): Observable<Proyecto> {
        return this.http.post<Proyecto>(`${this.baseUrl}/proyectos/`, data, { headers: this.getHeaders() });
    }

    deleteProyecto(id: number): Observable<void> {
        return this.http.delete<void>(`${this.baseUrl}/proyectos/${id}/`, { headers: this.getHeaders() });
    }

    updateProyecto(id: number, data: any): Observable<Proyecto> {
        return this.http.patch<Proyecto>(`${this.baseUrl}/proyectos/${id}/`, data, { headers: this.getHeaders() });
    }

    /** La ferralla acepta un proyecto nuevo: hasta entonces no sale en su dashboard ni entra en mesa. */
    aceptarProyecto(id: number): Observable<Proyecto> {
        return this.http.post<Proyecto>(`${this.baseUrl}/proyectos/${id}/aceptar/`, {}, { headers: this.getHeaders() });
    }

    getEdificios(usuarioId?: number): Observable<Edificio[]> {
        const params: Record<string, string> = usuarioId != null ? { usuario: String(usuarioId) } : {};
        return this.http.get<Edificio[]>(`${this.baseUrl}/edificios/`, { headers: this.getHeaders(), params });
    }

    createEdificio(data: { nombre: string; usuario: number }): Observable<Edificio> {
        return this.http.post<Edificio>(`${this.baseUrl}/edificios/`, data, { headers: this.getHeaders() });
    }

    /** Un edificio en el editor: sus plantas de abajo arriba con sus pastillas. */
    getEdificioPlantas(id: number): Observable<EdificioPlantas> {
        return this.http.get<EdificioPlantas>(`${this.baseUrl}/edificios/${id}/plantas/`, { headers: this.getHeaders() });
    }

    /** Guarda el edificio del editor: crea, cambia y quita sus forjados. */
    guardarEdificioPlantas(id: number, datos: EdificioPlantas): Observable<EdificioPlantas> {
        return this.http.put<EdificioPlantas>(`${this.baseUrl}/edificios/${id}/plantas/`, datos, { headers: this.getHeaders() });
    }

    /** Alta de un edificio con sus plantas (en estudio o para la ferralla). */
    crearEdificioConPlantas(datos: EdificioPlantas): Observable<EdificioPlantas> {
        return this.http.post<EdificioPlantas>(`${this.baseUrl}/edificios/con-plantas/`, datos, { headers: this.getHeaders() });
    }

    /** El ojo del edificio entero: aparta de la planificacion (o vuelve a poner) todo lo que tiene en estudio. */
    ocultarEdificioEnPlanificacion(id: number, oculto: boolean): Observable<{ oculto: boolean; forjados: number }> {
        return this.http.post<{ oculto: boolean; forjados: number }>(
            `${this.baseUrl}/edificios/${id}/planificacion/`, { oculto }, { headers: this.getHeaders() },
        );
    }

    /** Los festivos de una ferralla: el editor de edificios cuenta los laborables como el servidor. */
    getFestivosFerralla(usuarioId: number): Observable<string[]> {
        return this.http.get<string[]>(`${this.baseUrl}/edificios/festivos/`, {
            headers: this.getHeaders(), params: { usuario: String(usuarioId) },
        });
    }

    /** Borra un edificio con todos sus forjados (solo si todo esta en estudio). */
    deleteEdificio(id: number): Observable<void> {
        return this.http.delete<void>(`${this.baseUrl}/edificios/${id}/`, { headers: this.getHeaders() });
    }

    /** Archivar, paso 1: enlace firmado al .zip con todo el proyecto. */
    prepararArchivoProyecto(id: number): Observable<{ url: string; nombre: string }> {
        return this.http.post<{ url: string; nombre: string }>(`${this.baseUrl}/proyectos/${id}/archivo/`, {}, { headers: this.getHeaders() });
    }

    /** Archivar, paso 2: con el .zip guardado, borra sus ficheros de la plataforma. */
    archivarProyecto(id: number): Observable<Proyecto> {
        return this.http.post<Proyecto>(`${this.baseUrl}/proyectos/${id}/archivar/`, { confirmado: true }, { headers: this.getHeaders() });
    }

    /** Planta tipo: el proyecto, aun sin modulos, copia los de otro con todo lo suyo. */
    copiarProyectoDe(id: number, origen: number): Observable<Proyecto> {
        return this.http.post<Proyecto>(`${this.baseUrl}/proyectos/${id}/copiar-de/`, { origen }, { headers: this.getHeaders() });
    }

    /**
     * Import project structure with images from folder.
     * @param proyectoId - The project ID to import into
     * @param formData - FormData containing 'modulos' JSON and image files
     */
    importProjectStructure(proyectoId: number, formData: FormData): Observable<{
        status: string;
        proyecto_id: number;
        stats: {
            modulos: number;
            imagenes: number;
            detalles_fase: number;
            plano_cargado?: boolean;
            despiece_cargado?: boolean;
            base_tecnica_actualizada?: boolean;
            modulos_omitidos?: number;
            module_errors?: Array<{
                module: string;
                folder: string;
                errors: string[];
            }>;
            errors: string[];
        };
    }> {
        // Don't use Content-Type header - let browser set it with boundary for multipart
        return this.http.post<any>(`${this.baseUrl}/proyectos/${proyectoId}/import-structure/`, formData, {
            headers: this.getAuthHeaders()
        });
    }

    importProjectTechnicalData(proyectoId: number, formData: FormData): Observable<{
        status: string;
        proyecto_id: number;
        stats: TechnicalImportStats;
    }> {
        return this.http.post<any>(`${this.baseUrl}/proyectos/${proyectoId}/import-technical-data/`, formData, {
            headers: this.getAuthHeaders()
        });
    }

    // =========================================================================
    // USERS (Ferrallas)
    // =========================================================================
    getUsers(): Observable<User[]> {
        return this.http.get<PagedResponse<User>>(`${this.baseUrl}/users/`, { headers: this.getHeaders() })
            .pipe(map(response => response.results));
    }

    createUser(data: any): Observable<User> {
        return this.http.post<User>(`${this.baseUrl}/users/`, data, { headers: this.getHeaders() });
    }

    updateUser(id: number, data: any): Observable<User> {
        return this.http.patch<User>(`${this.baseUrl}/users/${id}/`, data, { headers: this.getHeaders() });
    }

    deleteUser(id: number): Observable<void> {
        return this.http.delete<void>(`${this.baseUrl}/users/${id}/`, { headers: this.getHeaders() });
    }

    getFerrallaCaptureConfig(id: number): Observable<FerrallaCaptureConfig> {
        return this.http.get<FerrallaCaptureConfig>(
            `${this.baseUrl}/users/${id}/capture-config/`,
            { headers: this.getHeaders() }
        );
    }

    updateFerrallaCaptureConfig(
        id: number,
        data: FerrallaCaptureConfigUpdate
    ): Observable<FerrallaCaptureConfig> {
        return this.http.put<FerrallaCaptureConfig>(
            `${this.baseUrl}/users/${id}/capture-config/`,
            data,
            { headers: this.getHeaders() }
        );
    }

    updateProyectoFiles(id: number, formData: FormData): Observable<Proyecto> {
        return this.http.patch<Proyecto>(`${this.baseUrl}/proyectos/${id}/`, formData, {
            headers: this.getAuthHeaders()
        });
    }

    // =========================================================================
    // MODULOS (paginated)
    // =========================================================================
    getModulos(proyectoId?: number): Observable<Modulo[]> {
        let url = `${this.baseUrl}/modulos/`;
        if (proyectoId) {
            url += `?proyecto=${proyectoId}`;
        }
        return this.http.get<PagedResponse<Modulo>>(url, { headers: this.getHeaders() })
            .pipe(
                expand(response => response.next
                    ? this.http.get<PagedResponse<Modulo>>(
                        this.normalizePaginationUrl(response.next),
                        { headers: this.getHeaders() }
                    )
                    : EMPTY
                ),
                map(response => response.results),
                reduce(
                    (modulos, page) => modulos.concat(page),
                    [] as Modulo[]
                )
            );
    }

    createModulo(data: any): Observable<Modulo> {
        return this.http.post<Modulo>(`${this.baseUrl}/modulos/`, data, { headers: this.getHeaders() });
    }

    getModuloImagenes(id: number): Observable<Imagen[]> {
        return this.http.get<Imagen[]>(`${this.baseUrl}/modulos/${id}/imagenes/`, { headers: this.getHeaders() });
    }

    cerrarModulo(id: number): Observable<Modulo> {
        return this.http.post<Modulo>(`${this.baseUrl}/modulos/${id}/cerrar/`, {}, { headers: this.getHeaders() });
    }

    markMesaQueueItemDone(itemId: number): Observable<MesaQueueItem> {
        return this.http.post<MesaQueueItem>(
            `${this.baseUrl}/mesa-queue-items/${itemId}/mark_done/`,
            {},
            { headers: this.getHeaders() }
        );
    }

    getProductionStats(params: { from?: string; to?: string; proyecto?: number; edificio?: number; rango?: 'proyecto' | 'edificio'; turno?: number; usuario?: number } = {}): Observable<ProductionStatsResponse> {
        const query = new URLSearchParams();
        if (params.from) query.set('from', params.from);
        // Solo la oficina: una ferralla, tal como la ve ella.
        if (params.usuario != null) query.set('usuario', String(params.usuario));
        if (params.turno != null) query.set('turno', String(params.turno));
        if (params.to) query.set('to', params.to);
        if (params.proyecto != null) query.set('proyecto', String(params.proyecto));
        if (params.edificio != null) query.set('edificio', String(params.edificio));
        // rango=proyecto: el servidor decide las fechas (del primer modulo terminado a hoy).
        if (params.rango) query.set('rango', params.rango);
        const qs = query.toString();
        const url = `${this.baseUrl}/stats/production/${qs ? '?' + qs : ''}`;
        return this.http.get<ProductionStatsResponse>(url, { headers: this.getHeaders() });
    }

    /** Planificacion a tres meses: la de la propia ferralla (la oficina elige con `usuario`). */
    getPlanificacion(usuario?: number): Observable<PlanificacionResponse> {
        const qs = usuario != null ? `?usuario=${usuario}` : '';
        return this.http.get<PlanificacionResponse>(`${this.baseUrl}/planificacion/${qs}`, { headers: this.getHeaders() });
    }

    /** Planificacion de Moden de una ferralla a seis meses, con sus fantasmas; la pestana 1 o la 2.
     *  Sin ferralla, la que elige el servidor. */
    getPlanificacionModen(vista: 1 | 2 = 1, ferralla: number | null = null): Observable<PlanificacionModenResponse> {
        const elegida = ferralla ? `&ferralla=${ferralla}` : '';
        return this.http.get<PlanificacionModenResponse>(`${this.baseUrl}/planificacion-moden/?vista=${vista}${elegida}`, { headers: this.getHeaders() });
    }

    /** Sustituye las capacidades de acopio de una ferralla (lista vacia: sin limite). */
    /** Capacidades del patio y, si se pasa, lo que fabrica al dia como mucho (null: no se sabe). */
    guardarAcopio(
        usuarioId: number, capacidades: AcopioCapacidad[], modulosDiaMax?: number | null,
        parcelas?: Array<{ edificio: number; bastidores: number | null }>,
    ): Observable<AcopioCapacidad[]> {
        const cuerpo: Record<string, unknown> = modulosDiaMax === undefined ? { capacidades } : { capacidades, modulos_dia_max: modulosDiaMax };
        if (parcelas?.length) cuerpo['parcelas'] = parcelas;
        return this.http.put<AcopioCapacidad[]>(
            `${this.baseUrl}/planificacion-moden/acopio/${usuarioId}/`, cuerpo, { headers: this.getHeaders() },
        );
    }

    /** Los camiones de cada forjado por montar de una ferralla (lo real y lo en estudio), por montaje. */
    getCamionesFerralla(usuarioId: number): Observable<{ camiones_por_dia: number; proyectos: CamionesForjado[] }> {
        return this.http.get<{ camiones_por_dia: number; proyectos: CamionesForjado[] }>(
            `${this.baseUrl}/planificacion-moden/camiones/${usuarioId}/`, { headers: this.getHeaders() },
        );
    }

    /** Camiones al dia de una ferralla y en cuantos dias salen sus forjados (null: los justos). */
    guardarCamionesFerralla(
        usuarioId: number, datos: { camiones_por_dia: number; proyectos: Array<{ id: number; dias_envio: number | null }> },
    ): Observable<{ camiones_por_dia: number; proyectos: Array<{ id: number; dias_envio: number | null }> }> {
        return this.http.put<{ camiones_por_dia: number; proyectos: Array<{ id: number; dias_envio: number | null }> }>(
            `${this.baseUrl}/planificacion-moden/camiones/${usuarioId}/`, datos, { headers: this.getHeaders() },
        );
    }

    /** Seguimiento de la oficina: las ferrallas y, con una elegida, como esta ahora. */
    getSeguimiento(usuario?: number): Observable<SeguimientoResponse> {
        const qs = usuario != null ? `?usuario=${usuario}` : '';
        return this.http.get<SeguimientoResponse>(`${this.baseUrl}/seguimiento/${qs}`, { headers: this.getHeaders() });
    }

    reiniciarModulo(id: number): Observable<Modulo> {
        return this.http.post<Modulo>(`${this.baseUrl}/modulos/${id}/reiniciar/`, {}, { headers: this.getHeaders() });
    }

    reiniciarFaseModulo(id: number, fase: ModuloFase): Observable<Modulo> {
        return this.http.post<Modulo>(
            `${this.baseUrl}/modulos/${id}/reiniciar-fase/`,
            { fase },
            { headers: this.getHeaders() }
        );
    }

    completarFaseModulo(id: number, fase: ModuloFase): Observable<Modulo> {
        return this.http.post<Modulo>(
            `${this.baseUrl}/modulos/${id}/completar-fase/`,
            { fase },
            { headers: this.getHeaders() }
        );
    }

    completarModulo(id: number): Observable<Modulo> {
        return this.http.post<Modulo>(`${this.baseUrl}/modulos/${id}/completar/`, {}, { headers: this.getHeaders() });
    }

    deleteModulo(id: number, force = false): Observable<void> {
        return this.http.delete<void>(
            `${this.baseUrl}/modulos/${id}/`,
            {
                headers: this.getHeaders(),
                params: force ? { force: 'true' } : {}
            }
        );
    }

    /** Borra el bastidor entero (con sus partes) y sus modulos; devuelve los que quedan. */
    /** Todos los bastidores del proyecto que aun no tienen fabricacion, con sus modulos. */
    deleteTodosBastidores(proyectoId: number, force = false): Observable<GrupoBastidor[]> {
        return this.http.post<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/eliminar-todos/`,
            { proyecto: proyectoId },
            { headers: this.getHeaders(), params: force ? { force: 'true' } : {} }
        );
    }

    deleteBastidor(id: number, force = false): Observable<GrupoBastidor[]> {
        return this.http.delete<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/${id}/`,
            {
                headers: this.getHeaders(),
                params: force ? { force: 'true' } : {}
            }
        );
    }

    getGruposBastidor(proyectoId: number): Observable<GrupoBastidor[]> {
        return this.http.get<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/?proyecto=${proyectoId}`,
            { headers: this.getHeaders() }
        );
    }

    moveModuloEntreBastidores(
        moduloId: number,
        grupoDestinoId: number | null,
        indexDestino: number | null = null,
    ): Observable<GrupoBastidor[]> {
        return this.http.post<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/move-modulo/`,
            {
                modulo_id: moduloId,
                grupo_destino_id: grupoDestinoId,
                index_destino: indexDestino,
            },
            { headers: this.getHeaders() }
        );
    }

    /** ``incidencia``: la que contó la ferralla al pulsar "Ordenar bastidores" (Moden no la necesita). */
    reorderBastidores(proyectoId: number, orden: number[], incidencia?: number): Observable<GrupoBastidor[]> {
        return this.http.post<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/reorder/`,
            incidencia ? { proyecto: proyectoId, orden, incidencia } : { proyecto: proyectoId, orden },
            { headers: this.getHeaders() }
        );
    }

    /** La ferralla cuenta por qué necesita cambiar el orden de los bastidores. */
    crearIncidenciaOrden(proyectoId: number, texto: string): Observable<IncidenciaOrden> {
        return this.http.post<IncidenciaOrden>(
            `${this.baseUrl}/proyectos/${proyectoId}/incidencias-orden/`,
            { texto },
            { headers: this.getHeaders() }
        );
    }

    /** La ferralla cuenta por qué necesita ordenar a mano la mesa superior de una línea. */
    crearIncidenciaOrdenSuperior(grupoId: number, texto: string): Observable<IncidenciaOrden> {
        return this.http.post<IncidenciaOrden>(
            `${this.baseUrl}/grupos-mesas/${grupoId}/incidencias-orden/`,
            { texto },
            { headers: this.getHeaders() }
        );
    }

    getIncidenciasOrden(proyectoId: number): Observable<IncidenciaOrden[]> {
        return this.http.get<IncidenciaOrden[]>(
            `${this.baseUrl}/proyectos/${proyectoId}/incidencias-orden/`,
            { headers: this.getHeaders() }
        );
    }

    /** Reparte el bastidor entre todas las mesas inferiores activas (2, 2B, 2C...). */
    /** ``incidencia``: la ferralla la necesita para cambiar lo que fijó Moden (dividir, llevar, apartar). */
    dividirBastidor(id: number, incidencia?: number): Observable<GrupoBastidor[]> {
        return this.http.post<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/${id}/dividir/`,
            incidencia ? { incidencia } : {},
            { headers: this.getHeaders() }
        );
    }

    /** Aparta el bastidor de las mesas o lo suelta para que entre en cola. */
    esperaBastidor(id: number, enEspera: boolean, incidencia?: number): Observable<GrupoBastidor[]> {
        return this.http.post<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/${id}/espera/`,
            incidencia ? { en_espera: enEspera, incidencia } : { en_espera: enEspera },
            { headers: this.getHeaders() }
        );
    }

    /** Lleva el bastidor a una mesa inferior y lo deja fijado alli; null lo suelta. */
    llevarBastidorAMesa(id: number, mesaId: number | null, incidencia?: number): Observable<GrupoBastidor[]> {
        return this.http.post<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/${id}/mesa/`,
            incidencia ? { mesa: mesaId, incidencia } : { mesa: mesaId },
            { headers: this.getHeaders() }
        );
    }

    /** Devuelve las partes al bastidor raiz con su orden original. */
    unirBastidor(id: number): Observable<GrupoBastidor[]> {
        return this.http.post<GrupoBastidor[]>(
            `${this.baseUrl}/grupos-bastidor/${id}/unir/`,
            {},
            { headers: this.getHeaders() }
        );
    }

    recalcularBastidores(
        proyectoId: number,
        estrategia: EstrategiaBastidor
    ): Observable<{ status: string; estrategia: EstrategiaBastidor; grupos: GrupoBastidor[] }> {
        return this.http.post<{ status: string; estrategia: EstrategiaBastidor; grupos: GrupoBastidor[] }>(
            `${this.baseUrl}/proyectos/${proyectoId}/recalcular-bastidores/`,
            { estrategia },
            { headers: this.getHeaders() }
        );
    }

    updateGrupoBastidor(id: number, data: { nombre: string }): Observable<GrupoBastidor> {
        return this.http.patch<GrupoBastidor>(
            `${this.baseUrl}/grupos-bastidor/${id}/`,
            data,
            { headers: this.getHeaders() }
        );
    }

    updateModulo(id: number, data: any): Observable<Modulo> {
        return this.http.patch<Modulo>(`${this.baseUrl}/modulos/${id}/`, data, { headers: this.getHeaders() });
    }

    // =========================================================================
    // MESAS (paginated)
    // =========================================================================
    getMesas(usuarioId?: number): Observable<Mesa[]> {
        let url = `${this.baseUrl}/mesas/`;
        if (usuarioId) {
            url += `?usuario=${usuarioId}`;
        }
        return this.http.get<PagedResponse<Mesa>>(url, { headers: this.getHeaders() })
            .pipe(map(response => response.results));
    }

    /** Pausas de las mesas de una ferralla que aún no han acabado (solo Moden). */
    getPausasMesa(usuarioId: number): Observable<PausaMesa[]> {
        return this.http.get<PausaMesa[]>(`${this.baseUrl}/pausas-mesa/`, { headers: this.getHeaders(), params: { usuario: String(usuarioId) } });
    }

    crearPausasMesa(data: NuevaPausaMesa): Observable<PausaMesa[]> {
        return this.http.post<PausaMesa[]>(`${this.baseUrl}/pausas-mesa/`, data, { headers: this.getHeaders() });
    }

    /** Reanuda la mesa; si la pausa estaba programada y no ha empezado, la quita. */
    terminarPausaMesa(id: number): Observable<void> {
        return this.http.post<void>(`${this.baseUrl}/pausas-mesa/${id}/terminar/`, {}, { headers: this.getHeaders() });
    }

    getGruposMesas(usuarioId?: number): Observable<GrupoMesas[]> {
        let url = `${this.baseUrl}/grupos-mesas/`;
        if (usuarioId) {
            url += `?usuario=${usuarioId}`;
        }
        return this.http.get<PagedResponse<GrupoMesas>>(url, { headers: this.getHeaders() })
            .pipe(map(response => response.results));
    }

    createGrupoMesas(data: Partial<GrupoMesas>): Observable<GrupoMesas> {
        return this.http.post<GrupoMesas>(`${this.baseUrl}/grupos-mesas/`, data, { headers: this.getHeaders() });
    }

    /** Pasar la superior a orden manual pide a la ferralla la ``incidencia``. */
    updateGrupoMesas(id: number, data: Partial<GrupoMesas> & { incidencia?: number }): Observable<GrupoMesas> {
        return this.http.patch<GrupoMesas>(`${this.baseUrl}/grupos-mesas/${id}/`, data, { headers: this.getHeaders() });
    }

    deleteGrupoMesas(id: number): Observable<void> {
        return this.http.delete<void>(`${this.baseUrl}/grupos-mesas/${id}/`, { headers: this.getHeaders() });
    }

    actualizarMesasGrupo(
        grupoId: number,
        cambios: { mesa_id: number; tipo?: 'INFERIOR' | 'SUPERIOR'; activa?: boolean }[],
    ): Observable<PlanificarGrupoResponse> {
        return this.http.post<PlanificarGrupoResponse>(
            `${this.baseUrl}/grupos-mesas/${grupoId}/actualizar-mesas/`,
            { cambios },
            { headers: this.getHeaders() }
        );
    }

    colaGrupoMesasAdd(grupoId: number, proyectoId: number): Observable<GrupoMesas> {
        return this.http.post<GrupoMesas>(
            `${this.baseUrl}/grupos-mesas/${grupoId}/cola/add/`,
            { proyecto: proyectoId },
            { headers: this.getHeaders() }
        );
    }

    colaGrupoMesasRemove(grupoId: number, proyectoId: number): Observable<GrupoMesas> {
        return this.http.post<GrupoMesas>(
            `${this.baseUrl}/grupos-mesas/${grupoId}/cola/remove/`,
            { proyecto: proyectoId },
            { headers: this.getHeaders() }
        );
    }

    colaGrupoMesasReorder(grupoId: number, proyectoIds: number[]): Observable<GrupoMesas> {
        return this.http.post<GrupoMesas>(
            `${this.baseUrl}/grupos-mesas/${grupoId}/cola/reorder/`,
            { proyecto_ids: proyectoIds },
            { headers: this.getHeaders() }
        );
    }

    createMesa(data: any): Observable<Mesa> {
        return this.http.post<Mesa>(`${this.baseUrl}/mesas/`, data, { headers: this.getHeaders() });
    }

    deleteMesa(id: number, force = false): Observable<void> {
        const url = force
            ? `${this.baseUrl}/mesas/${id}/?force=true`
            : `${this.baseUrl}/mesas/${id}/`;
        return this.http.delete<void>(url, { headers: this.getHeaders() });
    }

    addMesaToGrupo(grupoId: number, tipo: MesaTipo): Observable<GrupoMesaResumen> {
        return this.http.post<GrupoMesaResumen>(
            `${this.baseUrl}/grupos-mesas/${grupoId}/mesas/`,
            { tipo },
            { headers: this.getHeaders() }
        );
    }


    updateMesa(id: number, data: any): Observable<Mesa> {
        return this.http.patch<Mesa>(`${this.baseUrl}/mesas/${id}/`, data, { headers: this.getHeaders() });
    }

    getMesa(id: number): Observable<Mesa> {
        return this.http.get<Mesa>(`${this.baseUrl}/mesas/${id}/`, { headers: this.getHeaders() });
    }

    getMesaQueueItems(id: number): Observable<MesaQueueItem[]> {
        return this.http.get<MesaQueueItem[]>(`${this.baseUrl}/mesas/${id}/queue_items/`, { headers: this.getHeaders() });
    }

    /** Queues of several mesas in one request, keyed by mesa id (as string). */
    getMesasQueues(ids: number[]): Observable<Record<string, MesaQueueItem[]>> {
        const params: { [param: string]: string } = {};
        if (ids.length) params['ids'] = ids.join(',');
        return this.http.get<Record<string, MesaQueueItem[]>>(`${this.baseUrl}/mesas/colas/`, { headers: this.getHeaders(), params });
    }

    /**
     * Link a device to a Mesa using a pairing code.
     * This is used from the Dashboard to pair Mini-PCs showing a code.
     */
    pairDevice(mesaId: number, pairingCode: string): Observable<{ status: string }> {
        return this.http.post<{ status: string }>(`${this.baseUrl}/device/pair/`, {
            mesa_id: mesaId,
            pairing_code: pairingCode
        }, { headers: this.getHeaders() });
    }

    /**
     * Unbind a device from a Mesa.
     */
    unbindDevice(mesaId: number): Observable<{ status: string }> {
        return this.http.post<{ status: string }>(`${this.baseUrl}/device/unbind/`, {
            mesa_id: mesaId
        }, { headers: this.getHeaders() });
    }

    // =========================================================================
    // MODULO QUEUE ITEMS
    // =========================================================================
    addModuloToQueue(queueId: number, moduloId: number, position: number): Observable<ModuloQueueItem> {
        return this.http.post<ModuloQueueItem>(`${this.baseUrl}/modulo-queue-items/`, {
            queue: queueId,
            modulo: moduloId,
            position: position
        }, { headers: this.getHeaders() });
    }

    reorderModuloQueue(items: { id: number, position: number }[]): Observable<any> {
        return this.http.post(`${this.baseUrl}/modulo-queue-items/reorder/`, { items }, { headers: this.getHeaders() });
    }

    // =========================================================================
    // MESA QUEUE ITEMS
    // =========================================================================
    createMesaQueueItem(mesaId: number, moduloId: number, fase: string, imagenId: number | null, position: number): Observable<MesaQueueItem> {
        return this.http.post<MesaQueueItem>(`${this.baseUrl}/mesa-queue-items/`, {
            mesa: mesaId,
            modulo: moduloId,
            fase: fase,
            imagen: imagenId,
            position: position
        }, { headers: this.getHeaders() });
    }

    updateMesaQueueItem(id: number, data: any): Observable<MesaQueueItem> {
        return this.http.patch<MesaQueueItem>(`${this.baseUrl}/mesa-queue-items/${id}/`, data, { headers: this.getHeaders() });
    }

    moveMesaQueueItem(id: number, mesaId: number, position: number): Observable<MesaQueueItem> {
        return this.http.post<MesaQueueItem>(`${this.baseUrl}/mesa-queue-items/${id}/move/`, {
            mesa: mesaId,
            position: position
        }, { headers: this.getHeaders() });
    }

    marcarMesaQueueItemHecho(id: number): Observable<MesaQueueItem> {
        return this.http.post<MesaQueueItem>(`${this.baseUrl}/mesa-queue-items/${id}/marcar_hecho/`, {}, { headers: this.getHeaders() });
    }

    mostrarMesaQueueItem(id: number): Observable<MesaQueueItem> {
        return this.http.post<MesaQueueItem>(`${this.baseUrl}/mesa-queue-items/${id}/mostrar/`, {}, { headers: this.getHeaders() });
    }

    /** ``incidencia``: la ferralla la necesita para ordenar a mano una mesa superior. */
    reorderMesaQueue(items: { id: number, position: number }[], incidencia?: number): Observable<any> {
        const body = incidencia ? { items, incidencia } : { items };
        return this.http.post(`${this.baseUrl}/mesa-queue-items/reorder/`, body, { headers: this.getHeaders() });
    }

    deleteMesaQueueItem(id: number): Observable<void> {
        return this.http.delete<void>(`${this.baseUrl}/mesa-queue-items/${id}/`, { headers: this.getHeaders() });
    }

    // =========================================================================
    // FOTOS FABRICACION
    // =========================================================================
    getFotos(params: { modulo?: number | number[]; proyecto?: number; grupo_bastidor?: number | number[] }): Observable<FotoFabricacion[]> {
        let url = `${this.baseUrl}/fotos/`;
        const queryParts: string[] = [];
        if (params.modulo) {
            const ids = Array.isArray(params.modulo) ? params.modulo : [params.modulo];
            if (ids.length) queryParts.push(`modulo=${ids.join(',')}`);
        }
        if (params.proyecto) queryParts.push(`proyecto=${params.proyecto}`);
        if (params.grupo_bastidor) {
            const ids = Array.isArray(params.grupo_bastidor) ? params.grupo_bastidor : [params.grupo_bastidor];
            if (ids.length) queryParts.push(`grupo_bastidor=${ids.join(',')}`);
        }
        if (queryParts.length) url += '?' + queryParts.join('&');
        return this.http.get<FotoFabricacion[]>(url, { headers: this.getHeaders() });
    }

    downloadFotosZip(params: { modulo?: number | number[]; proyecto?: number; grupo_bastidor?: number | number[] }): Observable<Blob> {
        let url = `${this.baseUrl}/fotos/download_zip/`;
        const queryParts: string[] = [];
        if (params.modulo) {
            const ids = Array.isArray(params.modulo) ? params.modulo : [params.modulo];
            if (ids.length) queryParts.push(`modulo=${ids.join(',')}`);
        }
        if (params.proyecto) queryParts.push(`proyecto=${params.proyecto}`);
        if (params.grupo_bastidor) {
            const ids = Array.isArray(params.grupo_bastidor) ? params.grupo_bastidor : [params.grupo_bastidor];
            if (ids.length) queryParts.push(`grupo_bastidor=${ids.join(',')}`);
        }
        if (queryParts.length) url += '?' + queryParts.join('&');
        return this.http.get(url, {
            headers: this.getAuthHeaders(),
            responseType: 'blob'
        });
    }
}
