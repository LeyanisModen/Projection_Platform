import csv
import io
import json
import logging
import os
import re
import sqlite3
import tempfile
import unicodedata
import uuid
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.utils.text import get_valid_filename
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Max, Prefetch, Q
from rest_framework import permissions, viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from api.serializers import (
    ProyectoSerializer, UserSerializer, ModuloSerializer,
    ImagenSerializer, MesaSerializer, MesaResumenGrupoSerializer,
    ModuloQueueSerializer, ModuloQueueItemSerializer, MesaQueueItemSerializer,
    FotoFabricacionSerializer, GrupoMesasSerializer, DetalleModuloFaseSerializer,
    GrupoBastidorSerializer, FaseModuloSerializer,
    FerrallaCaptureConfigSerializer, DeviceCaptureConfigAckSerializer,
)
from api.models import (
    Modulo, Proyecto, Imagen, Mesa,
    ModuloQueue, ModuloQueueItem, MesaQueueItem,
    FotoFabricacion, GrupoMesas, GrupoMesasProyecto,
    DetalleModuloFase, MesaQueueStatus, ModuloEstado, Fase,
    GrupoBastidor, MaterialPieza, MaterialInformado, MaterialOrigenCheck,
    MaterialTipo, MesaTipo, UserProfile, EstrategiaColaSuperior,
    EventoFabricacion, EventoFabricacionTipo, LogMiniPC, IncidenciaOrden, IncidenciaOrdenTipo, HojaIncidencias, Camion,
)
from api.project_media import (
    collect_module_media,
    collect_project_media,
    delete_module_media,
    delete_unreferenced_storage_files,
    delete_project_media,
)
from api.elementos_sueltos import EXTENSIONES as EXCEL_EXTENSIONS
from api.module_features import annotate_modules_with_sd
from api.planificacion import peso_sueltos_de_base_tecnica
from api.queue_sync import (
    EARLY_IMAGE_INDEX_LIMIT,
    _ensure_project_in_group_queue,
    activar_siguiente,
    activate_queue_item,
    apply_queue_progress,
    capture_phase_assignment_hints,
    capture_queue_progress,
    close_showing_interval,
    record_step,
    registrar_revision,
    module_fabrication_started_map,
    module_reorderability,
    module_reorderability_map,
    reconcile_superior_queue_for_group,
    stash_showing_progress,
    reconcile_superior_queue_if_adaptive,
    register_superior_demand_for_mesa,
    proyecto_en_espera,
    siguiente_activable,
    sync_module_phases,
    sync_new_module,
    volver_al_anterior,
)
from django.utils import timezone
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.authtoken.models import Token


logger = logging.getLogger(__name__)


TECHNICAL_FIELD_ALIASES = {
    'espesor_cm': ['espesor_cm', 'espesor', 'canto', 'thickness_cm', 'thickness'],
    'peso_malla_inicial_kg': ['peso_malla_inicial_kg', 'peso_malla_inicial', 'malla_inicial_kg', 'peso_mallazo_inicial_kg'],
    'peso_malla_final_kg': ['peso_malla_final_kg', 'peso_malla_final', 'malla_final_kg', 'peso_mallazo_final_kg'],
    'peso_malla_manual_kg': ['peso_malla_manual_kg', 'peso_malla_manual', 'malla_manual_kg'],
    'desperdicio_kg': ['desperdicio_kg', 'desperdicio', 'peso_desperdicio_kg'],
    'cantidad_cortes': ['cantidad_cortes', 'cortes', 'numero_cortes'],
    'cantidad_refuerzos': ['cantidad_refuerzos', 'refuerzos', 'numero_refuerzos'],
    'peso_refuerzos_kg': ['peso_refuerzos_kg', 'peso_refuerzos'],
    'metros_refuerzos': ['metros_refuerzos', 'refuerzos_metros', 'refuerzos_metros_lineales', 'm_refuerzos', 'metros_refuerzo'],
    'cantidad_zunchos': ['cantidad_zunchos', 'zunchos', 'numero_zunchos'],
    'peso_zunchos_kg': ['peso_zunchos_kg', 'peso_zunchos'],
    'metros_zunchos': ['metros_zunchos', 'zunchos_metros', 'zunchos_metros_lineales', 'm_zunchos', 'metros_zuncho'],
    'cantidad_separadores': ['cantidad_separadores', 'separadores', 'numero_separadores'],
    'peso_separadores_kg': ['peso_separadores_kg', 'peso_separadores'],
    'metros_separadores': ['metros_separadores', 'separadores_metros', 'separadores_metros_lineales', 'm_separadores', 'metros_separador'],
    'cantidad_punzos': ['cantidad_punzos', 'punzos', 'numero_punzos'],
    'peso_punzos_kg': ['peso_punzos_kg', 'peso_punzos'],
    'metros_punzos': ['metros_punzos', 'punzos_metros', 'punzos_metros_lineales', 'm_punzos', 'metros_punzo'],
    'dificultad_fabricacion': ['dificultad_fabricacion', 'dificultad', 'complejidad'],
    'observaciones': ['observaciones', 'observacion', 'notas', 'comentarios'],
}
MODULE_FIELD_ALIASES = {
    'ancho_cm': [
        'ancho_cm', 'ancho', 'ancho_modulo_cm', 'ancho_modulo',
        'module_width_cm', 'module_width', 'width_cm', 'width',
        'canto_armado_cm', 'canto_armado', 'canto',
    ],
    'codigos_color': [
        'codigos_color', 'codigo_color', 'colores', 'color_codes', 'colors',
    ],
    'tipo_modulo': [
        'tipo_modulo', 'tipo', 'tipologia', 'tipologia_modulo', 'module_type',
    ],
    'num_bastidor': ['num_bastidor', 'numero_bastidor'],
}


# Canonicalizacion del valor leido del .db / csv / json para tipo_modulo.
# La BD original guarda 'CENTRAL GIRADO', 'LADO LARGO', etc. (con espacios).
# Nuestro modelo usa enums con underscore. Esto normaliza cualquiera de los
# formatos a la version canonica del modelo, o '' si no se reconoce.
TIPO_MODULO_VALUES = {
    'CENTRAL', 'CENTRAL_GIRADO', 'LADO_LARGO', 'LADO_CORTO', 'ESQUINA',
}


def _normalize_tipo_modulo(raw):
    if raw is None:
        return ''
    text = str(raw).strip().upper()
    if not text:
        return ''
    # Colapsa espacios/guiones a underscore y descarta acentos
    canonical = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii')
    canonical = re.sub(r'[^A-Z0-9]+', '_', canonical).strip('_')
    if canonical in TIPO_MODULO_VALUES:
        return canonical
    # Casos extra: por si el origen viene en plural o con sufijos
    alias_map = {
        'CENTRALES': 'CENTRAL',
        'CENTRALES_GIRADOS': 'CENTRAL_GIRADO',
        'GIRADO': 'CENTRAL_GIRADO',
        'CENTRAL_ROTADO': 'CENTRAL_GIRADO',
        'LADOS_LARGOS': 'LADO_LARGO',
        'LADOS_CORTOS': 'LADO_CORTO',
        'ESQUINAS': 'ESQUINA',
    }
    return alias_map.get(canonical, '')

MODULE_NAME_ALIASES = ['modulo', 'modulo_nombre', 'nombre_modulo', 'module', 'module_name']
FASE_ALIASES = ['fase', 'phase', 'subfase', 'fase_nombre']
PHASE_PREFIXES = {
    'inf': 'INFERIOR',
    'inferior': 'INFERIOR',
    'sup': 'SUPERIOR',
    'superior': 'SUPERIOR',
}
ACTIVE_QUEUE_STATUSES = ['EN_COLA', 'MOSTRANDO']


def _modules_with_reorder_data(queryset):
    return annotate_modules_with_sd(queryset).prefetch_related(
        'detalles_fase',
        Prefetch(
            'mesa_queue_items',
            queryset=(
                MesaQueueItem.objects
                .filter(status=MesaQueueStatus.MOSTRANDO)
                .select_related('mesa')
            ),
            to_attr='reorder_showing_items',
        ),
        Prefetch(
            'mesa_queue_items',
            queryset=(
                MesaQueueItem.objects
                .filter(fase='INFERIOR')
                .select_related('mesa')
            ),
            to_attr='inferior_queue_items',
        ),
    )


def _grupos_with_reorder_data(queryset):
    return queryset.select_related(
        'proyecto',
        'proyecto__usuario',
        'proyecto__usuario__profile',
        'mesa_preferida',
    ).prefetch_related(
        Prefetch(
            'modulos',
            queryset=_modules_with_reorder_data(Modulo.objects.all()),
        )
    )


def _prevision_bastidores(proyecto):
    """grupo_bastidor_id -> {'mesa', 'partes'}: la mesa inferior a la que iria
    cada bastidor si el proyecto entrara ahora en su linea. Es el mismo
    reparto que hace el plan al entrar: un proyecto solo entra cuando el
    anterior ha terminado, asi que se equilibra solo, con las mesas vacias,
    respetando lo fijado a mano y lo ya fabricado; y si las mesas no acaban
    a la vez, el ultimo bastidor se divide entre ellas (``partes``: mesa,
    modulos y etiqueta de cada parte, la raiz primero). Sirve para enseñar
    repartidos los proyectos que aun no tienen cola en las mesas; solo
    calcula, no cambia nada."""
    try:
        linea = (
            GrupoMesas.objects.filter(proyectos_cola__proyecto=proyecto, activa=True)
            .order_by('proyectos_cola__orden', 'id').first()
            or GrupoMesas.objects.filter(usuario_id=proyecto.usuario_id, activa=True)
            .order_by('nombre', 'id').first()
        )
        if linea is None:
            return {}
        mesas_inf = list(linea.mesas.filter(tipo=MesaTipo.INFERIOR, activa=True).order_by('indice'))
        if not mesas_inf:
            return {}
        fuera = Modulo.objects.filter(proyecto=proyecto).filter(
            Q(grupo_bastidor__en_espera=True)
            | (Q(grupo_bastidor__asignado_a__isnull=False) & ~Q(grupo_bastidor__asignado_a=linea))
        ).values_list('id', flat=True)
        pins = GrupoMesasViewSet._bastidor_pins(proyecto, mesas_inf)
        vacias = [0] * len(mesas_inf)
        plan = GrupoMesasViewSet._build_plan_sequences(
            proyecto,
            num_inferiores=len(mesas_inf),
            excluded_phase_keys={(mid, fase) for mid in fuera for fase in ('INFERIOR', 'SUPERIOR')},
            initial_loads_inf=vacias,
            mesa_pins=pins,
        )
        prevision = {
            resumen['grupo_bastidor_id']: {'mesa': mesas_inf[resumen['target_inferior_idx']].id, 'partes': None}
            for resumen in plan['group_summaries']
            if resumen.get('grupo_bastidor_id')
        }
        division = GrupoMesasViewSet._division_del_ultimo(plan, vacias, pins)
        if division is not None:
            bastidor, pendientes, cuotas, cargas = division
            modulos_por_parte = GrupoBastidorViewSet._modulos_por_parte(pendientes, cuotas)
            base = bastidor.nombre or f'Bastidor {bastidor.indice}'
            partes, usadas = [], set()
            # Como al replanificar tras dividir: la raiz a la mesa mas libre y
            # cada parte a una mesa distinta.
            for j, modulos in enumerate(modulos_por_parte):
                libres = [i for i in range(len(mesas_inf)) if i not in usadas] or list(range(len(mesas_inf)))
                destino = min(libres, key=lambda i: (cargas[i], i))
                usadas.add(destino)
                cargas[destino] += len(modulos)
                letra = chr(ord('B') + j - 1) if j else ''
                partes.append({
                    'mesa': mesas_inf[destino].id,
                    'modulos': [m.id for m in modulos],
                    'etiqueta': (f'{base} {letra}' if bastidor.nombre else f'{base}{letra}') if letra else bastidor.etiqueta,
                })
            prevision[bastidor.id] = {'mesa': partes[0]['mesa'], 'partes': partes}
    except Exception:
        logger.exception('No se pudo prever el reparto de bastidores del proyecto %s', proyecto.pk)
        return {}
    return prevision


def _de_la_ferralla(user, proyecto):
    """El proyecto es de esta ferralla y existe para ella: un fantasma no."""
    return proyecto.usuario_id == user.id and not proyecto.fantasma


def _is_admin(user):
    return bool(user and (user.is_staff or user.is_superuser))


INCIDENCIA_ORDEN_MIN_CARACTERES = 3
INCIDENCIA_ORDEN_MAX_CARACTERES = 1000
# La incidencia abre el orden mientras la ferralla tiene el proyecto abierto;
# pasado este rato hay que volver a contarla (pestaña olvidada abierta).
INCIDENCIA_ORDEN_VIGENCIA = timedelta(hours=12)


def _incidencia_orden_data(incidencia):
    usuario = incidencia.usuario
    grupo = incidencia.grupo_mesas
    return {
        'id': incidencia.id,
        'tipo': incidencia.tipo,
        'proyecto': incidencia.proyecto_id,
        'grupo_mesas': incidencia.grupo_mesas_id,
        'grupo_mesas_nombre': grupo.nombre if grupo else None,
        'texto': incidencia.texto,
        'creada_at': incidencia.creada_at,
        'usuario': usuario.username if usuario else None,
        'cambios': incidencia.cambios,
    }


def _texto_incidencia_orden(request):
    """El texto de la incidencia o None si no cuenta nada."""
    texto = str(request.data.get('texto') or '').strip()
    if len(texto) < INCIDENCIA_ORDEN_MIN_CARACTERES:
        return None
    return texto[:INCIDENCIA_ORDEN_MAX_CARACTERES]


HOJA_INCIDENCIAS_MAX_BYTES = 30 * 1024 * 1024


def _hoja_incidencias_data(hoja, user):
    usuario = hoja.subido_por
    return {
        'id': hoja.id,
        'nombre': hoja.nombre_original,
        'tamano': hoja.tamano,
        # Ruta relativa: pasa por el nginx del frontend con la cookie de /media/.
        'url': hoja.archivo.url if hoja.archivo else None,
        'subido_at': hoja.subido_at,
        'subido_por': (usuario.get_full_name() or usuario.username) if usuario else None,
        'de_moden': _is_admin(usuario),
        # La ferralla borra lo que ha subido ella (una hoja equivocada); Moden, cualquiera.
        'puede_borrar': _is_admin(user) or (usuario is not None and usuario.id == user.id),
    }


def _error_hoja_incidencias(archivo):
    """Por que no se acepta este fichero, o None si es un PDF que cabe."""
    nombre = archivo.name or 'El fichero'
    if not nombre.lower().endswith('.pdf'):
        return f'{nombre}: solo se pueden subir PDF.'
    if archivo.size > HOJA_INCIDENCIAS_MAX_BYTES:
        return f'{nombre}: pesa más de 30 MB.'
    cabecera = archivo.read(1024)
    archivo.seek(0)
    if b'%PDF' not in cabecera:
        return f'{nombre}: no es un PDF válido.'
    return None


INCIDENCIA_ORDEN_SIN_TEXTO = 'Cuenta qué ha pasado para necesitar cambiar el orden.'
BASTIDORES_SIN_INCIDENCIA = (
    'Para cambiar los bastidores pulsa "Modificar bastidores" y cuenta la incidencia. '
    'Si ya lo has hecho, recarga la página.'
)
SUPERIOR_SIN_INCIDENCIA = (
    'Para ordenar a mano la mesa superior hay que contar antes la incidencia. '
    'Si ya lo has hecho, recarga la página.'
)


def _incidencia_orden_abierta(user, incidencia_id, *, proyecto=None, grupo_mesas=None):
    """La incidencia con la que la ferralla ordena: suya, reciente y del
    proyecto (bastidores) o de la línea (superior). None si no vale."""
    try:
        incidencia_id = int(incidencia_id)
    except (TypeError, ValueError):
        return None
    filtro = {'proyecto': proyecto, 'tipo': IncidenciaOrdenTipo.BASTIDORES}
    if grupo_mesas is not None:
        filtro = {'grupo_mesas': grupo_mesas, 'tipo': IncidenciaOrdenTipo.SUPERIOR}
    return IncidenciaOrden.objects.filter(
        pk=incidencia_id,
        usuario=user,
        creada_at__gte=timezone.now() - INCIDENCIA_ORDEN_VIGENCIA,
        **filtro,
    ).first()


def _sumar_cambio_orden(incidencia):
    IncidenciaOrden.objects.filter(pk=incidencia.pk).update(cambios=F('cambios') + 1)


def _volver_al_anterior(mesa):
    """409 con el motivo si no se puede; si no, la imagen en la que queda."""
    with transaction.atomic():
        mesa = Mesa.objects.select_for_update().get(pk=mesa.pk)
        item, motivo = volver_al_anterior(mesa)
    if item is None:
        return Response({'detail': motivo}, status=status.HTTP_409_CONFLICT)
    return Response({'status': 'ok', 'item': item.id, 'index': mesa.current_image_index})


def _respuesta_si_en_pausa(mesa):
    """409 si Moden ha puesto la mesa en pausa: no avanza hasta que acabe."""
    from api.pausas import pausa_activa

    pausa = pausa_activa(mesa)
    if pausa is None:
        return None
    return Response({'detail': 'Mesa en pausa.', 'pausa': pausa}, status=status.HTTP_409_CONFLICT)


CAPTURE_DAY_ORDER = {
    day: index
    for index, day in enumerate(['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'])
}


def _capture_config_status(mesa):
    if not mesa.device_token_hash:
        return 'unlinked'
    if mesa.capture_config_error:
        return 'error'
    if mesa.capture_config_applied_revision >= mesa.capture_config_revision:
        return 'applied'
    return 'pending'


CAPTURE_WINDOW_MARGIN_MINUTES = 30


def _mesas_sin_camara():
    """Mesas cuya camara no responde (variable MESAS_SIN_CAMARA="27,28"):
    su player no intenta hacer fotos hasta que se quite."""
    valor = os.environ.get('MESAS_SIN_CAMARA', '')
    return {int(parte) for parte in valor.replace(' ', '').split(',') if parte.isdigit()}


def _capture_window(profile):
    """Ventana de captura del mini-PC: todos los turnos activos con media hora
    de margen a cada lado; con un turno de noche, el dia entero (el servicio
    del mini-PC solo entiende una franja sin cruzar la medianoche)."""
    from api.turnos import turnos_de, ventana_de_captura
    return ventana_de_captura(turnos_de(profile), CAPTURE_WINDOW_MARGIN_MINUTES)


def _turnos_payload(profile):
    from api.turnos import turnos_de
    return [
        {
            'indice': turno.indice,
            'nombre': turno.nombre,
            'activo': turno.activo,
            'personas': turno.personas,
            'horario': [
                {
                    'day': day,
                    'start_time': turno.horario[day][0].strftime('%H:%M'),
                    'end_time': turno.horario[day][1].strftime('%H:%M'),
                }
                for day in sorted(turno.horario, key=lambda d: CAPTURE_DAY_ORDER.get(d, 99))
            ],
        }
        for turno in turnos_de(profile, solo_activos=False)
    ]


def _guardar_turnos(profile, turnos):
    """Persist the shifts (``[{'nombre', 'activo', 'horario': {'MON': (time, time)}}]``)
    and keep the legacy single-schedule fields in step with all active shifts.

    Returns True when something changed.
    """
    nuevos = [
        {
            'nombre': turno['nombre'],
            'activo': turno['activo'],
            'personas': int(turno.get('personas') or 0),
            'horario': {
                day: [tramo[0].strftime('%H:%M'), tramo[1].strftime('%H:%M')]
                for day, tramo in sorted(turno['horario'].items(), key=lambda item: CAPTURE_DAY_ORDER.get(item[0], 99))
            },
        }
        for turno in turnos
    ]
    changed = (profile.turnos or []) != nuevos
    if changed:
        _apuntar_turnos(profile, nuevos)
    profile.turnos = nuevos
    # Lo antiguo (una franja por dia) resume todos los turnos activos.
    from datetime import time as dtime
    union = {}
    for turno in turnos:
        if not turno['activo']:
            continue
        for day, (inicio, fin) in turno['horario'].items():
            fin_dia = dtime(23, 59) if fin <= inicio else fin
            previo = union.get(day)
            union[day] = (min(previo[0], inicio), max(previo[1], fin_dia)) if previo else (inicio, fin_dia)
    if union:
        changed = _guardar_horario(profile, union) or changed
    return changed


def _apuntar_turnos(profile, nuevos):
    """Los turnos nuevos valen desde hoy: las estadisticas de los dias de
    antes siguen con los que habia (api.turnos.Vigencias)."""
    from api.models import HistorialTurnos
    from api.turnos import PRINCIPIO, turnos_a_json, turnos_de

    if not HistorialTurnos.objects.filter(ferralla_id=profile.user_id).exists():
        # Sin historial: lo que habia hasta hoy, desde siempre.
        HistorialTurnos.objects.create(
            ferralla_id=profile.user_id, desde=PRINCIPIO,
            turnos=turnos_a_json(turnos_de(profile, solo_activos=False)),
        )
    HistorialTurnos.objects.update_or_create(
        ferralla_id=profile.user_id, desde=timezone.localdate(), defaults={'turnos': nuevos},
    )


def _horario_payload(profile):
    horario = profile.horario_por_dia()
    return [
        {
            'day': day,
            'start_time': horario[day][0].strftime('%H:%M'),
            'end_time': horario[day][1].strftime('%H:%M'),
        }
        for day in sorted(horario, key=lambda d: CAPTURE_DAY_ORDER.get(d, 99))
    ]


def _guardar_horario(profile, horario):
    """Persist ``{'MON': (time, time), ...}`` and keep the legacy fields in step.

    Returns True when something changed.
    """
    nuevo = {
        day: [tramo[0].strftime('%H:%M'), tramo[1].strftime('%H:%M')]
        for day, tramo in horario.items()
    }
    dias = sorted(nuevo, key=lambda d: CAPTURE_DAY_ORDER.get(d, 99))
    inicio = min(tramo[0] for tramo in horario.values())
    fin = max(tramo[1] for tramo in horario.values())
    changed = any([
        (profile.capture_horario or {}) != nuevo,
        list(profile.capture_active_days or []) != dias,
        profile.capture_start_time != inicio,
        profile.capture_end_time != fin,
    ])
    if changed:
        profile.capture_horario = nuevo
        profile.capture_active_days = dias
        profile.capture_start_time = inicio
        profile.capture_end_time = fin
    return changed


def _ferralla_capture_config_payload(user, mesas=None):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    if mesas is None:
        mesas = Mesa.objects.filter(usuario=user).order_by('nombre', 'id')
    window_start, window_end = _capture_window(profile)
    return {
        'user_id': user.id,
        'active_days': sorted(
            profile.capture_active_days or [],
            key=lambda day: CAPTURE_DAY_ORDER.get(day, 99),
        ),
        'start_time': profile.capture_start_time.strftime('%H:%M'),
        'end_time': profile.capture_end_time.strftime('%H:%M'),
        'horario': _horario_payload(profile),
        'turnos': _turnos_payload(profile),
        'capture_window': {'start_time': window_start, 'end_time': window_end},
        'interval_seconds': profile.capture_interval_seconds,
        'check_times': ['06:00', '09:00', '12:00', '15:00'],
        'mesas': [
            {
                'id': mesa.id,
                'nombre': mesa.nombre,
                'is_linked': bool(mesa.device_token_hash),
                'image_rotation': mesa.image_rotation,
                'revision': mesa.capture_config_revision,
                'applied_revision': mesa.capture_config_applied_revision,
                'requested_at': mesa.capture_config_requested_at,
                'applied_at': mesa.capture_config_applied_at,
                'error': mesa.capture_config_error or '',
                'status': _capture_config_status(mesa),
            }
            for mesa in mesas
        ],
    }


def _canonicalize_key(value):
    if value is None:
        return ''
    normalized = unicodedata.normalize('NFKD', str(value))
    ascii_only = normalized.encode('ascii', 'ignore').decode('ascii')
    ascii_only = ascii_only.strip().lower()
    ascii_only = re.sub(r'[^a-z0-9]+', '_', ascii_only)
    return ascii_only.strip('_')


def _clean_cell(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if value == '':
            return None
    return value


def _row_to_canonical_dict(row):
    return {
        _canonicalize_key(key): _clean_cell(value)
        for key, value in row.items()
    }


def _extract_value(row, aliases):
    for alias in aliases:
        value = row.get(_canonicalize_key(alias))
        if value is not None:
            return value
    return None


def _normalize_phase(value):
    if value is None:
        return None
    canonical = _canonicalize_key(value)
    return PHASE_PREFIXES.get(canonical)


DECIMAL_FIELDS_2_PLACES = {
    'espesor_cm',
    'peso_malla_inicial_kg',
    'peso_malla_final_kg',
    'peso_malla_manual_kg',
    'desperdicio_kg',
    'peso_refuerzos_kg',
    'peso_zunchos_kg',
    'peso_separadores_kg',
    'peso_punzos_kg',
    'metros_refuerzos',
    'metros_zunchos',
    'metros_separadores',
    'metros_punzos',
    'dificultad_fabricacion',
    'ancho_cm',
}


def _coerce_field_value(target_field, value):
    """Round decimal fields to 2 places so they fit the model's DecimalField precision."""
    if value is None or target_field not in DECIMAL_FIELDS_2_PLACES:
        return value
    try:
        dec = Decimal(str(value))
    except (TypeError, InvalidOperation):
        return value
    return dec.quantize(Decimal('0.01'))


def _extract_detail_fields(row, prefix=None):
    detail_fields = {}
    for target_field, aliases in TECHNICAL_FIELD_ALIASES.items():
        search_aliases = list(aliases)
        if prefix:
            prefixed = []
            for alias in aliases:
                canonical_alias = _canonicalize_key(alias)
                prefixed.extend([
                    f'{prefix}_{canonical_alias}',
                    f'{prefix}{canonical_alias}',
                ])
            search_aliases = prefixed + search_aliases
        value = _extract_value(row, search_aliases)
        if value is not None:
            detail_fields[target_field] = _coerce_field_value(target_field, value)
    return detail_fields


def _extract_module_fields(row):
    module_fields = {}
    for target_field, aliases in MODULE_FIELD_ALIASES.items():
        value = _extract_value(row, aliases)
        if value is not None:
            if target_field == 'tipo_modulo':
                normalized = _normalize_tipo_modulo(value)
                if normalized:
                    module_fields[target_field] = normalized
            else:
                module_fields[target_field] = _coerce_field_value(target_field, value)
    return module_fields


def _normalize_technical_records(records):
    normalized_records = []

    for raw_row in records:
        row = _row_to_canonical_dict(raw_row)
        modulo_nombre = _extract_value(row, MODULE_NAME_ALIASES)
        module_fields = _extract_module_fields(row)

        if not modulo_nombre:
            continue

        explicit_phase = _normalize_phase(_extract_value(row, FASE_ALIASES))
        explicit_fields = _extract_detail_fields(row)

        if explicit_phase and explicit_fields:
            normalized_records.append({
                'modulo_nombre': modulo_nombre,
                'fase': explicit_phase,
                'fields': explicit_fields,
                'module_fields': module_fields,
            })
            continue

        record_added = False
        for prefix, fase in PHASE_PREFIXES.items():
            prefixed_fields = _extract_detail_fields(row, prefix=prefix)
            if not prefixed_fields:
                continue
            record_added = True
            normalized_records.append({
                'modulo_nombre': modulo_nombre,
                'fase': fase,
                'fields': prefixed_fields,
                'module_fields': module_fields,
            })

        if not record_added and module_fields:
            normalized_records.append({
                'modulo_nombre': modulo_nombre,
                'fase': None,
                'fields': {},
                'module_fields': module_fields,
            })

    return normalized_records


def _flatten_json_technical_data(payload):
    if isinstance(payload, list):
        return payload

    if isinstance(payload, dict):
        for key in ['records', 'rows', 'items', 'data', 'detalles', 'detalles_fase']:
            value = payload.get(key)
            if isinstance(value, list):
                return value

        modules = payload.get('modulos')
        if isinstance(modules, list):
            flattened = []
            for module in modules:
                if not isinstance(module, dict):
                    continue
                modulo_nombre = module.get('nombre') or module.get('modulo') or module.get('modulo_nombre')
                ancho_cm = module.get('ancho_cm') or module.get('ancho') or module.get('ancho_modulo_cm')
                for detalle in module.get('detalles_fase', []):
                    if not isinstance(detalle, dict):
                        continue
                    flattened.append({
                        'modulo': modulo_nombre,
                        'ancho_cm': ancho_cm,
                        **detalle,
                    })
            return flattened

    return []


def _load_technical_records_from_sqlite(uploaded_file):
    """Read both the legacy `resumen` table (per-module technical data) and,
    if present, the per-piece materials tables (refuerzos, zunchos,
    separadores, punzonamientos, barras_solape_zunchos). Returns a tuple
    `(technical_records, materiales_pieces)`. Materials tables are optional;
    if the .db doesn't include them, `materiales_pieces` is an empty list.
    """
    temp_path = None
    connection = None
    try:
        suffix = os.path.splitext(uploaded_file.name)[1] or '.db'
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp_file:
            for chunk in uploaded_file.chunks():
                temp_file.write(chunk)
            temp_path = temp_file.name

        connection = sqlite3.connect(temp_path)
        connection.row_factory = sqlite3.Row
        cursor = connection.cursor()

        table_names = {
            row[0]
            for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if 'resumen' not in table_names:
            raise ValidationError('La base SQLite no contiene la tabla "resumen".')

        technical_records = []
        for row in cursor.execute("SELECT * FROM resumen ORDER BY id"):
            row_dict = dict(row)
            module_name = row_dict.get('nombre_modulo')
            if not module_name:
                continue

            ancho_cm = (
                row_dict.get('ancho_cm')
                or row_dict.get('canto_armado_cm')
                or row_dict.get('canto_armado')
                or row_dict.get('canto')
            )
            if ancho_cm in [None, '']:
                ancho_cm = 17

            # Concatenate color slots (pos_color_1..pos_color_8) into a
            # single string of 8 chars, padding empty / None with 'x'.
            color_chars = []
            for i in range(1, 9):
                raw = row_dict.get(f'pos_color_{i}')
                if raw in [None, '']:
                    color_chars.append('x')
                else:
                    ch = str(raw).strip().lower()
                    color_chars.append(ch[0] if ch else 'x')
            codigos_color = ''.join(color_chars) or 'xxxxxxxx'

            # Malla hecha a mano (barra a barra, sin pedido ni desperdicio): su
            # peso no viene en ninguna columna de piezas, solo dentro de
            # peso_total. Lo que peso_total tiene de mas sobre la suma de las
            # piezas es esa malla, repartida a partes iguales entre las fases.
            def _kg(column):
                try:
                    return float(row_dict.get(column))
                except (TypeError, ValueError):
                    return None

            manual_inf = manual_sup = None
            peso_total = _kg('peso_total')
            if peso_total is not None:
                piezas = sum(_kg(column) or 0.0 for column in (
                    'peso_mallazo_recortado_inf', 'peso_mallazo_recortado_sup',
                    'peso_refuerzos_inf', 'peso_refuerzos_sup',
                    'peso_zunchos', 'peso_punzonamientos', 'peso_separadores',
                ))
                resto = round(peso_total - piezas, 2)
                if resto >= 0.5:
                    manual_inf = round(resto / 2, 2)
                    manual_sup = round(resto - manual_inf, 2)
                else:
                    # Con peso_total en la base, un modulo sin malla manual la pone a cero.
                    manual_inf = manual_sup = 0.0

            technical_records.append({
                'modulo': module_name,
                'ancho_cm': ancho_cm,
                'codigos_color': codigos_color,
                'tipo_modulo': row_dict.get('tipo_modulo'),
                'num_bastidor': row_dict.get('num_bastidor'),
                'inf_peso_malla_inicial_kg': row_dict.get('peso_mallazo_pedido_inf'),
                'sup_peso_malla_inicial_kg': row_dict.get('peso_mallazo_pedido_sup'),
                'inf_desperdicio_kg': row_dict.get('peso_mallazo_desperdicio_inf'),
                'sup_desperdicio_kg': row_dict.get('peso_mallazo_desperdicio_sup'),
                'inf_peso_malla_final_kg': row_dict.get('peso_mallazo_recortado_inf'),
                'sup_peso_malla_final_kg': row_dict.get('peso_mallazo_recortado_sup'),
                'inf_peso_malla_manual_kg': manual_inf,
                'sup_peso_malla_manual_kg': manual_sup,
                # Cuts split per phase (older DBs had a single numero_cortes_mallazo)
                'inf_cantidad_cortes': row_dict.get('numero_cortes_mallazo_inf')
                                       or row_dict.get('numero_cortes_mallazo'),
                'sup_cantidad_cortes': row_dict.get('numero_cortes_mallazo_sup'),
                'inf_cantidad_refuerzos': row_dict.get('cantidad_refuerzos_inf'),
                'sup_cantidad_refuerzos': row_dict.get('cantidad_refuerzos_sup'),
                'inf_peso_refuerzos_kg': row_dict.get('peso_refuerzos_inf'),
                'sup_peso_refuerzos_kg': row_dict.get('peso_refuerzos_sup'),
                # 'longitud_*' in the DB maps to metros_* on our side
                'inf_metros_refuerzos': row_dict.get('longitud_refuerzos_inf')
                                        or row_dict.get('metros_refuerzos_inf'),
                'sup_metros_refuerzos': row_dict.get('longitud_refuerzos_sup')
                                        or row_dict.get('metros_refuerzos_sup'),
                'inf_cantidad_zunchos': row_dict.get('cantidad_zunchos'),
                'inf_peso_zunchos_kg': row_dict.get('peso_zunchos'),
                'inf_metros_zunchos': row_dict.get('longitud_zunchos')
                                      or row_dict.get('metros_zunchos'),
                'inf_cantidad_punzos': row_dict.get('cantidad_punzonamientos'),
                'inf_peso_punzos_kg': row_dict.get('peso_punzonamientos'),
                'inf_metros_punzos': row_dict.get('longitud_punzonamientos')
                                     or row_dict.get('metros_punzonamientos'),
                'inf_cantidad_separadores': row_dict.get('cantidad_separadores'),
                'inf_peso_separadores_kg': row_dict.get('peso_separadores'),
                'inf_metros_separadores': row_dict.get('longitud_separadores')
                                          or row_dict.get('metros_separadores'),
            })

        materiales_pieces = _read_materiales_tables(cursor, table_names)

        return technical_records, materiales_pieces
    except sqlite3.Error as exc:
        raise ValidationError(f'No se pudo leer la base SQLite: {str(exc)}')
    finally:
        if connection is not None:
            connection.close()
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)


def _read_materiales_tables(cursor, table_names):
    """Read the per-piece materials tables from the project .db.

    All five tables are optional; we read whichever ones are present so
    older .db files keep working. Returns a list of dicts with the
    canonical fields the importer will persist as MaterialPieza rows:
      { tipo, capa, modulo, subtipo, longitud }

    Domain rules:
      - refuerzos / barras_solape_zunchos carry an explicit `capa`.
      - zunchos / separadores / punzonamientos always belong to the
        inferior phase (no `capa` column in source).
      - subtipo is the canonical id within a tipo:
          refuerzo / barra_solape -> str(int(diametro))      e.g. '10'
          zuncho / punzo          -> tipo string, uppercased  e.g. 'Z1'
          separador               -> int(altura*100) as cm   e.g. '20'
    """
    pieces = []

    def _capa(value):
        if not value:
            return None
        v = str(value).strip().upper()
        if v in ('INF', 'INFERIOR'):
            return 'INFERIOR'
        if v in ('SUP', 'SUPERIOR'):
            return 'SUPERIOR'
        return None

    if 'refuerzos' in table_names:
        for row in cursor.execute(
            "SELECT modulo, capa, diametro, longitud FROM refuerzos"
        ):
            modulo = (row['modulo'] or '').strip()
            capa = _capa(row['capa'])
            if not modulo or capa is None or row['diametro'] is None or row['longitud'] is None:
                continue
            pieces.append({
                'tipo': 'REFUERZO',
                'capa': capa,
                'modulo': modulo,
                'subtipo': str(int(round(float(row['diametro'])))),
                'longitud': float(row['longitud']),
            })

    if 'barras_solape_zunchos' in table_names:
        for row in cursor.execute(
            "SELECT modulo, capa, diametro, longitud FROM barras_solape_zunchos"
        ):
            modulo = (row['modulo'] or '').strip()
            capa = _capa(row['capa'])
            if not modulo or capa is None or row['diametro'] is None or row['longitud'] is None:
                continue
            pieces.append({
                'tipo': 'BARRA_SOLAPE',
                'capa': capa,
                'modulo': modulo,
                'subtipo': str(int(round(float(row['diametro'])))),
                'longitud': float(row['longitud']),
            })

    if 'zunchos' in table_names:
        for row in cursor.execute("SELECT modulo, tipo, longitud FROM zunchos"):
            modulo = (row['modulo'] or '').strip()
            tipo = (row['tipo'] or '').strip().upper()
            if not modulo or not tipo or row['longitud'] is None:
                continue
            pieces.append({
                'tipo': 'ZUNCHO',
                'capa': 'INFERIOR',
                'modulo': modulo,
                'subtipo': tipo,
                'longitud': float(row['longitud']),
            })

    if 'separadores' in table_names:
        for row in cursor.execute(
            "SELECT modulo, altura, longitud_total FROM separadores"
        ):
            modulo = (row['modulo'] or '').strip()
            if not modulo or row['altura'] is None or row['longitud_total'] is None:
                continue
            altura_cm = int(round(float(row['altura']) * 100))
            pieces.append({
                'tipo': 'SEPARADOR',
                'capa': 'INFERIOR',
                'modulo': modulo,
                'subtipo': str(altura_cm),
                'longitud': float(row['longitud_total']),
            })

    if 'punzonamientos' in table_names:
        for row in cursor.execute("SELECT modulo, tipo, longitud FROM punzonamientos"):
            modulo = (row['modulo'] or '').strip()
            tipo = (row['tipo'] or '').strip().upper()
            if not modulo or not tipo or row['longitud'] is None:
                continue
            pieces.append({
                'tipo': 'PUNZO',
                'capa': 'INFERIOR',
                'modulo': modulo,
                'subtipo': tipo,
                'longitud': float(row['longitud']),
            })

    return pieces


def _load_technical_records_from_upload(uploaded_file):
    """Returns (technical_records, materiales_pieces). Non-SQLite uploads
    (json/csv) carry no materials and return [] for the second element."""
    filename = uploaded_file.name.lower()

    if filename.endswith('.db') or filename.endswith('.sqlite') or filename.endswith('.sqlite3'):
        return _load_technical_records_from_sqlite(uploaded_file)

    content = uploaded_file.read()
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = content.decode('latin-1')

    if filename.endswith('.json'):
        return _flatten_json_technical_data(json.loads(text)), []

    if filename.endswith('.csv'):
        reader = csv.DictReader(io.StringIO(text))
        return list(reader), []

    raise ValidationError('Formato no soportado. Usa un archivo JSON, CSV o SQLite (.db).')


def _load_project_technical_source(proyecto):
    source = proyecto.fichero_datos_tecnicos
    if not source:
        return [], []
    source.open('rb')
    try:
        return _load_technical_records_from_upload(source)
    finally:
        source.close()


def _replace_project_technical_source(proyecto, uploaded_file):
    old_name = (
        proyecto.fichero_datos_tecnicos.name
        if proyecto.fichero_datos_tecnicos
        else None
    )
    storage = proyecto.fichero_datos_tecnicos.storage
    # Antes de guardarla: al guardar, una subida grande se mueve de sitio.
    proyecto.peso_elementos_sueltos_kg = peso_sueltos_de_base_tecnica(uploaded_file)
    uploaded_file.seek(0)
    proyecto.fichero_datos_tecnicos.save(
        os.path.basename(uploaded_file.name),
        uploaded_file,
        save=False,
    )
    proyecto.datos_tecnicos_actualizados_at = timezone.now()
    proyecto.save(update_fields=[
        'fichero_datos_tecnicos',
        'datos_tecnicos_actualizados_at',
        'peso_elementos_sueltos_kg',
    ])
    new_name = proyecto.fichero_datos_tecnicos.name
    if old_name and old_name != new_name:
        transaction.on_commit(
            lambda: storage.delete(old_name),
            robust=True,
        )


def _module_name_without_repeat_suffix(value):
    name = str(value or '').rstrip()
    if name.upper().endswith('-R'):
        return name[:-2]
    return name


def _module_repeat_name(value):
    base_name = _module_name_without_repeat_suffix(value)
    return f'{base_name[:198]}-R'


def _persist_materiales_pieces(proyecto, pieces):
    """Replace the project's MaterialPieza rows with the imported batch.

    Modules are matched by `Modulo.nombre`. Pieces whose module is not in
    the project are stored with `modulo=None` so the data isn't lost; the
    aggregations later filter by FK so they're effectively ignored. The
    whole batch runs in one transaction: the project either ends up with
    all the new pieces or with none.
    """
    stats = {'created': 0, 'orphan': 0, 'total': len(pieces)}
    if not pieces:
        return stats

    modulos = list(proyecto.modulos.all())
    modulo_by_name = {m.nombre: m for m in modulos}
    for modulo in modulos:
        modulo_by_name.setdefault(
            _module_name_without_repeat_suffix(modulo.nombre),
            modulo,
        )

    with transaction.atomic():
        MaterialPieza.objects.filter(proyecto=proyecto).delete()

        batch = []
        for p in pieces:
            modulo = (
                modulo_by_name.get(p['modulo'])
                or modulo_by_name.get(_module_name_without_repeat_suffix(p['modulo']))
            )
            if modulo is None:
                stats['orphan'] += 1
            batch.append(MaterialPieza(
                proyecto=proyecto,
                modulo=modulo,
                tipo=p['tipo'],
                capa=p['capa'],
                subtipo=p['subtipo'],
                longitud=Decimal(str(p['longitud'])),
            ))
        if batch:
            MaterialPieza.objects.bulk_create(batch, batch_size=500)
            stats['created'] = len(batch)

    return stats


def _resolve_modulo_for_record(proyecto, modulo_nombre):
    """
    Busca un modulo del proyecto por nombre tolerando prefijos comunes.
    Acepta coincidencia exacta o cualquier variacion con prefijos MOD_, MOD-, MODULO_, MODULO-.
    Devuelve (None, None) cuando no hay match — no es un error, significa que el
    registro tecnico no corresponde a ningun modulo del proyecto (se omite silenciosamente).
    """
    target = str(modulo_nombre).strip()
    if not target:
        return None, None

    candidates = {target}
    # Intentar sin prefijo comun (ej: MOD_A01 -> A01)
    for prefix in ('MODULO_', 'MODULO-', 'MOD_', 'MOD-'):
        if target.upper().startswith(prefix):
            candidates.add(target[len(prefix):])
    # Intentar con prefijo (ej: A01 -> MOD_A01, MODULO_A01)
    for prefix in ('MOD_', 'MODULO_'):
        candidates.add(f'{prefix}{target}')

    repeat_candidates = set()
    for candidate in candidates:
        base_candidate = _module_name_without_repeat_suffix(candidate)
        repeat_candidates.update({candidate, base_candidate, f'{base_candidate}-R'})
    candidates = repeat_candidates

    name_filter = Q()
    for cand in candidates:
        name_filter |= Q(nombre__iexact=cand)

    queryset = proyecto.modulos.filter(name_filter)

    matches = list(queryset[:2])
    if not matches:
        # No es un error: el registro tecnico no tiene contraparte en el proyecto
        return None, None
    if len(matches) > 1:
        return None, f'El nombre de modulo "{modulo_nombre}" esta repetido en el proyecto'
    return matches[0], None


def _natural_sort_key(value):
    parts = re.split(r'(\d+)', value or '')
    return [int(part) if part.isdigit() else part.lower() for part in parts]


def _get_prefetched_detail(modulo, fase):
    details = getattr(modulo, '_prefetched_objects_cache', {}).get('detalles_fase')
    if details is not None:
        for detail in details:
            if detail.fase == fase:
                return detail
        return None
    return modulo.detalles_fase.filter(fase=fase).first()


def _get_module_planning_width(modulo, fallback_length):
    if modulo.ancho_cm not in [None, '']:
        try:
            width = Decimal(modulo.ancho_cm)
        except (TypeError, InvalidOperation):
            width = None
        if width and width > 0:
            return width

    for fase in ['INFERIOR', 'SUPERIOR']:
        detail = _get_prefetched_detail(modulo, fase)
        if not detail or detail.espesor_cm in [None, '']:
            continue
        try:
            width = Decimal(detail.espesor_cm)
        except (TypeError, InvalidOperation):
            continue
        if width > 0:
            return width
    return fallback_length


def _get_project_rack_length(proyecto):
    try:
        value = Decimal(proyecto.bastidor_longitud_efectiva_cm)
        return value if value > 0 else Decimal('114')
    except (TypeError, InvalidOperation, AttributeError):
        return Decimal('114')


def _get_project_crane_limit(proyecto):
    try:
        value = Decimal(proyecto.peso_maximo_grua_kg)
        return value if value > 0 else None
    except (TypeError, InvalidOperation, AttributeError):
        return None


def _get_module_planning_weight(modulo):
    try:
        value = modulo.peso_total_kg
        return Decimal(value) if value is not None else None
    except (TypeError, InvalidOperation):
        return None


def _get_inferior_difficulty(modulo):
    detail = _get_prefetched_detail(modulo, 'INFERIOR')
    if not detail or detail.dificultad_fabricacion in [None, '']:
        return Decimal('0')
    try:
        return Decimal(detail.dificultad_fabricacion)
    except (TypeError, InvalidOperation):
        return Decimal('0')


def _num_bastidor(value):
    """Numero de bastidor de la base tecnica (1, 2...) o None si no lo trae."""
    if value in (None, ''):
        return None
    try:
        numero = int(float(str(value).strip().replace(',', '.')))
    except (TypeError, ValueError):
        return None
    return numero if numero > 0 else None


def _build_bastidor_groups(proyecto, modulos, estrategia=None):
    """Los bastidores del proyecto, en orden de fabricacion.

    Si la base tecnica trae ``num_bastidor`` (Moden ya los ha hecho para el
    acopio), cada numero es un bastidor, en orden de numero y con sus modulos
    por nombre; los que no lo traigan se calculan detras como siempre.
    """
    numerados = {}
    sin_numero = []
    for modulo in modulos:
        numero = getattr(modulo, 'num_bastidor', None)
        if numero:
            numerados.setdefault(numero, []).append(modulo)
        else:
            sin_numero.append(modulo)
    if numerados:
        groups = [
            sorted(numerados[numero], key=lambda modulo: _natural_sort_key(modulo.nombre))
            for numero in sorted(numerados)
        ]
        if sin_numero:
            groups.extend(_calcular_bastidores(proyecto, sin_numero, estrategia))
        return groups
    return _calcular_bastidores(proyecto, modulos, estrategia)


def _nombres_bastidores(grouped):
    """'Bastidor N' con el numero de Moden si lo trae; si no, el siguiente libre."""
    usados = {g[0].num_bastidor for g in grouped if g and getattr(g[0], 'num_bastidor', None)}
    nombres = []
    siguiente = 1
    for indice, modulos_in_group in enumerate(grouped, start=1):
        numero = getattr(modulos_in_group[0], 'num_bastidor', None) if modulos_in_group else None
        if not numero:
            if not usados:
                numero = indice
            else:
                while siguiente in usados:
                    siguiente += 1
                numero = siguiente
                usados.add(numero)
        nombres.append(f'Bastidor {numero}')
    return nombres


def _calcular_bastidores(proyecto, modulos, estrategia=None):
    """Calcula los bastidores agrupando modulos por su orden natural.

    estrategia:
      - 'SECUENCIAL' (default): corta al superar longitud o peso de grua.
      - 'AISLAR_CENTRAL_GIRADO': ademas de los limites, corta el bastidor
        cada vez que el tipo del modulo cambia entre 'CENTRAL_GIRADO' y
        cualquier otro tipo (los CENTRAL_GIRADO viajan en bastidores propios).

    Cuando el proyecto tiene limite de grua y falta el peso de un modulo,
    ese modulo se aisla para no declarar seguro un grupo de peso desconocido.
    """
    bastidor_longitud = _get_project_rack_length(proyecto)
    crane_limit = _get_project_crane_limit(proyecto)

    if estrategia is None:
        estrategia = getattr(proyecto, 'estrategia_bastidor', 'SECUENCIAL') or 'SECUENCIAL'

    def _is_girado(modulo):
        return getattr(modulo, 'tipo_modulo', '') == 'CENTRAL_GIRADO'

    ordered = sorted(modulos, key=lambda modulo: _natural_sort_key(modulo.nombre))
    groups = []
    current_group = []
    current_width = Decimal('0')
    current_weight = Decimal('0')
    current_is_girado = None  # None hasta que cae el primer modulo

    for modulo in ordered:
        modulo_width = _get_module_planning_width(modulo, bastidor_longitud)
        modulo_weight = (
            _get_module_planning_weight(modulo)
            if crane_limit is not None
            else Decimal('0')
        )

        if crane_limit is not None and modulo_weight is None:
            if current_group:
                groups.append(current_group)
            groups.append([modulo])
            current_group = []
            current_width = Decimal('0')
            current_weight = Decimal('0')
            current_is_girado = None
            continue

        tipo_switch = (
            estrategia == 'AISLAR_CENTRAL_GIRADO'
            and current_group
            and current_is_girado is not None
            and _is_girado(modulo) != current_is_girado
        )
        length_overflow = (
            current_group and current_width + modulo_width > bastidor_longitud
        )
        weight_overflow = (
            crane_limit is not None
            and current_group
            and current_weight + modulo_weight > crane_limit
        )

        if tipo_switch or length_overflow or weight_overflow:
            groups.append(current_group)
            current_group = [modulo]
            current_width = modulo_width
            current_weight = modulo_weight or Decimal('0')
            current_is_girado = _is_girado(modulo)
        else:
            current_group.append(modulo)
            current_width += modulo_width
            current_weight += modulo_weight or Decimal('0')
            if current_is_girado is None:
                current_is_girado = _is_girado(modulo)

    if current_group:
        groups.append(current_group)

    return groups


def _persist_bastidor_groups(proyecto):
    """
    Calcula y persiste los GrupoBastidor del proyecto.
    Solo se debe llamar cuando el proyecto aun no tiene grupos (primera vez tras importar datos tecnicos).
    """
    from api.models import GrupoBastidor

    modulos = list(
        proyecto.modulos.select_related('proyecto').prefetch_related('detalles_fase')
    )
    if not modulos:
        return 0

    grouped = _build_bastidor_groups(proyecto, modulos)

    created_groups = 0
    for indice, (modulos_in_group, nombre) in enumerate(
        zip(grouped, _nombres_bastidores(grouped)), start=1,
    ):
        grupo = GrupoBastidor.objects.create(
            proyecto=proyecto,
            indice=indice,
            nombre=nombre,
        )
        created_groups += 1
        # Asigna grupo + orden_intra 1..N en el orden devuelto por
        # _build_bastidor_groups (orden natural por nombre dentro del grupo).
        for orden, m in enumerate(modulos_in_group, start=1):
            proyecto.modulos.filter(id=m.id).update(
                grupo_bastidor=grupo,
                orden_intra=orden,
            )

    return created_groups


def _assign_modulo_to_group_on_create(modulo, force_new_group=False):
    """
    Al crear un modulo nuevo en un proyecto que ya tiene grupos calculados,
    lo anade al ultimo grupo si cabe, o crea un grupo nuevo.
    ``force_new_group`` abre bastidor nuevo aunque quepa en el ultimo.
    """
    from api.models import GrupoBastidor

    proyecto = modulo.proyecto
    if not proyecto.datos_tecnicos_importados:
        return

    if modulo.num_bastidor:
        # Su bastidor de Moden: con los que ya lo tienen o, si es el primero
        # de ese numero, uno nuevo al final con ese nombre.
        companero = (
            proyecto.modulos.filter(num_bastidor=modulo.num_bastidor, grupo_bastidor__isnull=False)
            .exclude(pk=modulo.pk)
            .select_related('grupo_bastidor__dividido_de')
            .first()
        )
        if companero is not None:
            grupo = companero.grupo_bastidor.dividido_de or companero.grupo_bastidor
            max_orden = grupo.modulos.aggregate(mx=Max('orden_intra'))['mx'] or 0
            modulo.grupo_bastidor = grupo
            modulo.orden_intra = max_orden + 1
        else:
            ultimo = proyecto.grupos_bastidor.order_by('-indice').first()
            modulo.grupo_bastidor = GrupoBastidor.objects.create(
                proyecto=proyecto,
                indice=(ultimo.indice + 1) if ultimo else 1,
                nombre=f'Bastidor {modulo.num_bastidor}',
            )
            modulo.orden_intra = 1
        modulo.save(update_fields=['grupo_bastidor', 'orden_intra'])
        return

    bastidor_longitud = _get_project_rack_length(proyecto)
    crane_limit = _get_project_crane_limit(proyecto)

    modulo_width = _get_module_planning_width(modulo, bastidor_longitud)
    modulo_weight = (
        _get_module_planning_weight(modulo)
        if crane_limit is not None
        else Decimal('0')
    )

    ultimo_grupo = (
        proyecto.grupos_bastidor.order_by('-indice').first()
    )
    if ultimo_grupo is None:
        nuevo = GrupoBastidor.objects.create(proyecto=proyecto, indice=1, nombre='Bastidor 1')
        modulo.grupo_bastidor = nuevo
        modulo.orden_intra = 1
        modulo.save(update_fields=['grupo_bastidor', 'orden_intra'])
        return

    modulos_en_grupo = list(ultimo_grupo.modulos.all())
    suma_actual = sum(
        (_get_module_planning_width(m, bastidor_longitud) for m in modulos_en_grupo),
        Decimal('0'),
    )
    if crane_limit is None:
        peso_cabe = True
    else:
        pesos_actuales = [
            _get_module_planning_weight(m) for m in modulos_en_grupo
        ]
        peso_cabe = (
            modulo_weight is not None
            and all(weight is not None for weight in pesos_actuales)
            and sum(pesos_actuales, Decimal('0')) + modulo_weight <= crane_limit
        )
    estrategia = proyecto.estrategia_bastidor or 'SECUENCIAL'
    tipo_cabe = not (
        estrategia == 'AISLAR_CENTRAL_GIRADO'
        and modulos_en_grupo
        and (
            modulos_en_grupo[0].tipo_modulo == 'CENTRAL_GIRADO'
        ) != (modulo.tipo_modulo == 'CENTRAL_GIRADO')
    )

    if not force_new_group and suma_actual + modulo_width <= bastidor_longitud and peso_cabe and tipo_cabe:
        modulo.grupo_bastidor = ultimo_grupo
        max_orden = ultimo_grupo.modulos.aggregate(
            mx=Max('orden_intra')
        )['mx'] or 0
        modulo.orden_intra = max_orden + 1
    else:
        siguiente_indice = ultimo_grupo.indice + 1
        nuevo = GrupoBastidor.objects.create(
            proyecto=proyecto,
            indice=siguiente_indice,
            nombre=f'Bastidor {siguiente_indice}',
        )
        modulo.grupo_bastidor = nuevo
        modulo.orden_intra = 1
    modulo.save(update_fields=['grupo_bastidor', 'orden_intra'])


def _merge_inferior_sequences_for_superior(sequences):
    """Mezcla N colas inferiores en una secuencia superior round-robin.

    Empieza por la cola cuyo modulo de cabeza es mas dificil (asi se
    estira el trabajo facil al final). Tras cada extraccion, avanza al
    siguiente indice (modulo) entre las colas; cuando una se agota,
    sigue rotando por las que quedan.
    """
    queues = [list(seq) for seq in sequences]
    if not any(queues):
        return []

    # Indice de la cola por la que empezamos: la que tenga el modulo
    # mas dificil en cabeza. Estable: en empate, gana la mas a la
    # izquierda (es decir, la mesa con menor indice).
    start_idx = 0
    best_difficulty = None
    for idx, queue in enumerate(queues):
        if not queue:
            continue
        diff = _get_inferior_difficulty(queue[0])
        if best_difficulty is None or diff > best_difficulty:
            best_difficulty = diff
            start_idx = idx

    merged = []
    cursor = start_idx
    n = len(queues)
    while any(queues):
        # Rota desde `cursor` hasta encontrar una cola con elementos.
        for _ in range(n):
            if queues[cursor]:
                merged.append(queues[cursor].pop(0))
                cursor = (cursor + 1) % n
                break
            cursor = (cursor + 1) % n
    return merged


def _collect_anchored_item_ids_for_grupo(grupo):
    """IDs de MesaQueueItem del grupo que no deben moverse al replanificar
    tras un switch de tipos o una desactivacion de mesa.

    - Items INFERIOR cuyo bastidor (grupo_bastidor) tiene >=1 modulo con
      inferior_hecho=True (bastidor 'en curso').
    - Items SUPERIOR cuyo modulo tiene >=1 FotoFabricacion fase SUPERIOR
      registrada (item 'a mitad del proceso').
    """
    active_items = MesaQueueItem.objects.filter(
        mesa__grupo=grupo,
        status__in=ACTIVE_QUEUE_STATUSES,
    ).select_related('modulo')

    bastidores_en_curso = set(
        Modulo.objects.filter(
            grupo_bastidor__isnull=False,
            inferior_hecho=True,
        ).values_list('grupo_bastidor_id', flat=True)
    )

    modulos_sup_en_proceso = set(
        FotoFabricacion.objects.filter(
            mesa__grupo=grupo,
            fase='SUPERIOR',
        ).values_list('modulo_id', flat=True)
    )

    anchored = set()
    for item in active_items:
        if item.fase == 'INFERIOR':
            gb_id = item.modulo.grupo_bastidor_id
            if gb_id is not None and gb_id in bastidores_en_curso:
                anchored.add(item.id)
        elif item.fase == 'SUPERIOR':
            if item.modulo_id in modulos_sup_en_proceso:
                anchored.add(item.id)

    return anchored


def _mostrar_la_primera_superior(mesa):
    """Mesa superior reordenada a mano: se proyecta la primera de su cola.

    En orden manual manda la ferralla, aunque la que estaba en mesa ya este
    empezada: vuelve a la cola guardando su paso (y sus fotos siguen con su
    modulo), y retoma ahi cuando le toque.
    """
    mesa = Mesa.objects.select_for_update().get(pk=mesa.pk)
    activos = list(
        mesa.queue_items.filter(status__in=ACTIVE_QUEUE_STATUSES)
        .select_related('modulo').order_by('position', 'id')
    )
    actual = next((item for item in activos if item.status == MesaQueueStatus.MOSTRANDO), None)
    if not activos or actual is None or actual.pk == activos[0].pk:
        return
    stash_showing_progress(actual, mesa.current_image_index)
    actual.status = MesaQueueStatus.EN_COLA
    actual.save(update_fields=['status'])
    activate_queue_item(mesa, activos[0])


def _collect_replan_anchor_ids_for_grupo(grupo):
    """Superior work that must survive a rebuild of the grupo's queues.

    Inferior work is never anchored: the plan carries it (the bastidor being
    fabricated stays on its mesa and a displaced phase resumes on the image
    it was on). Superior work keeps today's behaviour: a phase with photos
    or past the setup images stays where it is, as long as its mesa is still
    an active superior mesa.
    """
    modulos_sup_en_proceso = set(
        FotoFabricacion.objects.filter(
            mesa__grupo=grupo,
            fase='SUPERIOR',
        ).values_list('modulo_id', flat=True)
    )
    orden_manual = grupo.estrategia_cola_superior == EstrategiaColaSuperior.MANUAL
    anchored = set()
    items = MesaQueueItem.objects.select_related('mesa').filter(
        mesa__grupo=grupo,
        fase='SUPERIOR',
        status__in=ACTIVE_QUEUE_STATUSES,
    )
    for item in items:
        if not item.mesa.activa or item.mesa.tipo != MesaTipo.SUPERIOR:
            continue
        if orden_manual:
            # La ferralla ordeno la cola superior a mano: no se rehace.
            anchored.add(item.id)
            continue
        if item.modulo_id in modulos_sup_en_proceso:
            anchored.add(item.id)
        elif (
            item.status == MesaQueueStatus.MOSTRANDO
            and item.mesa.current_image_index > EARLY_IMAGE_INDEX_LIMIT
        ):
            anchored.add(item.id)
    return anchored


def _distribute_superior_sequence(superior_sequence, num_superiores):
    """Reparte la cola superior entre M mesas en round-robin simple.

    Devuelve una lista de M listas, una por mesa SUPERIOR. La mesa con
    indice 1 (posicion 0) recibe el primer modulo, la 2 el segundo,
    etc. Garantiza que cargas queden balanceadas (diferencia maxima 1).
    """
    if num_superiores <= 0:
        return []
    superior_sequences = [[] for _ in range(num_superiores)]
    for offset, modulo in enumerate(superior_sequence):
        superior_sequences[offset % num_superiores].append(modulo)
    return superior_sequences


class CustomAuthToken(ObtainAuthToken):
    def post(self, request, *args, **kwargs):
        serializer = self.serializer_class(data=request.data,
                                           context={'request': request})
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data['user']
        token, created = Token.objects.get_or_create(user=user)
        response = Response({
            'token': token.key,
            'user_id': user.pk,
            'username': user.username,
            'is_staff': user.is_staff,
            'is_superuser': user.is_superuser
        })
        # Same-origin cookie so <img src="/media/..."> can authenticate.
        from api.media_access import set_user_cookie
        set_user_cookie(response, token.key)
        return response


class UserViewSet(viewsets.ModelViewSet):
    """
    API endpoint that allows users to be viewed or edited.
    """
    # queryset = User.objects.all().order_by("-date_joined")
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = User.objects.select_related('profile').prefetch_related('contactos', 'direcciones').order_by("-date_joined")
        if not _is_admin(self.request.user):
            return queryset.filter(id=self.request.user.id)
        if self.action == 'list':
            return queryset.filter(is_superuser=False)
        return queryset

    @action(detail=True, methods=['get', 'put'], url_path='capture-config')
    def capture_config(self, request, pk=None):
        # La ferralla gestiona su propio horario; Moden puede tocar cualquiera.
        if not _is_admin(request.user) and str(request.user.id) != str(pk):
            return Response({'detail': 'Forbidden'}, status=403)

        ferralla = self.get_object()
        if request.method == 'GET':
            return Response(_ferralla_capture_config_payload(ferralla))

        serializer = FerrallaCaptureConfigSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # Turnos, cada uno con su jornada por dia. Lo de antes (una jornada por
        # dia, o una sola franja para todos los dias) se sigue aceptando.
        turnos = None
        if data.get('turnos'):
            turnos = [
                {
                    'nombre': turno['nombre'],
                    'activo': turno['activo'],
                    'personas': turno.get('personas', 0),
                    'horario': {item['day']: (item['start_time'], item['end_time']) for item in turno['horario']},
                }
                for turno in data['turnos']
            ]
            horario = None
        elif data.get('horario'):
            horario = {
                item['day']: (item['start_time'], item['end_time'])
                for item in data['horario']
            }
        else:
            horario = {
                day: (data['start_time'], data['end_time'])
                for day in data['active_days']
            }
        rotations = {
            item['mesa_id']: int(item['image_rotation'])
            for item in data.get('rotations', [])
        }

        with transaction.atomic():
            profile, _ = UserProfile.objects.get_or_create(user=ferralla)
            profile = UserProfile.objects.select_for_update().get(pk=profile.pk)
            mesas = list(
                Mesa.objects.select_for_update()
                .filter(usuario=ferralla)
                .order_by('nombre', 'id')
            )
            mesa_ids = {mesa.id for mesa in mesas}
            unknown_ids = sorted(set(rotations) - mesa_ids)
            if unknown_ids:
                raise ValidationError({
                    'rotations': (
                        'Las siguientes mesas no pertenecen a esta ferralla: '
                        + ', '.join(str(mesa_id) for mesa_id in unknown_ids)
                    )
                })

            if turnos is not None:
                horario_changed = _guardar_turnos(profile, turnos)
            else:
                # Formato antiguo: cambia el horario del primer turno.
                from api.turnos import turnos_de
                actuales = turnos_de(profile, solo_activos=False)
                horario_changed = _guardar_turnos(profile, [
                    {'nombre': t.nombre, 'activo': t.activo, 'horario': horario if i == 0 else t.horario}
                    for i, t in enumerate(actuales)
                ])
            interval_changed = profile.capture_interval_seconds != data['interval_seconds']
            schedule_changed = horario_changed or interval_changed
            if schedule_changed:
                profile.capture_interval_seconds = data['interval_seconds']
                profile.save(update_fields=[
                    'turnos',
                    'capture_horario',
                    'capture_active_days',
                    'capture_start_time',
                    'capture_end_time',
                    'capture_interval_seconds',
                ])

            for mesa in mesas:
                rotation_changed = (
                    mesa.id in rotations
                    and mesa.image_rotation != rotations[mesa.id]
                )
                if not schedule_changed and not rotation_changed:
                    continue
                if rotation_changed:
                    mesa.image_rotation = rotations[mesa.id]
                mesa.capture_config_revision += 1
                mesa.capture_config_error = ''
                update_fields = [
                    'capture_config_revision',
                    'capture_config_error',
                ]
                if rotation_changed:
                    update_fields.append('image_rotation')
                mesa.save(update_fields=update_fields)

        return Response(_ferralla_capture_config_payload(ferralla))


class ProyectoViewSet(viewsets.ModelViewSet):
    """
    API endpoint que permite ver, crear, editar y borrar proyectos.
    """
    queryset = Proyecto.objects.select_related('usuario', 'usuario__profile').all().order_by("nombre")
    serializer_class = ProyectoSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _annotate_counts(self, queryset):
        from django.db.models import Count, IntegerField, OuterRef, Subquery
        from django.db.models.functions import Coalesce
        # Subconsultas: otro Count con join multiplicaria las filas de los de abajo.
        hojas = HojaIncidencias.objects.filter(proyecto=OuterRef('pk')).order_by().values('proyecto')
        return queryset.annotate(
            _hojas_incidencias=Coalesce(
                Subquery(hojas.annotate(n=Count('id')).values('n')[:1], output_field=IntegerField()), 0,
            ),
            _hojas_incidencias_ultima=Subquery(hojas.annotate(m=Max('subido_at')).values('m')[:1]),
            _grupos_count=Count('grupos_bastidor', distinct=True),
            _modulos_count=Count('modulos', distinct=True),
            _modulos_completados=Count(
                'modulos',
                filter=Q(modulos__estado__in=['COMPLETADO', 'CERRADO']),
                distinct=True,
            ),
            _checks_total=Count('checks', distinct=True),
            _checks_completados=Count(
                'checks', filter=Q(checks__completado=True), distinct=True,
            ),
            _checks_bloqueantes_pendientes=Count(
                'checks',
                filter=Q(checks__bloquea_produccion=True, checks__completado=False),
                distinct=True,
            ),
        )

    def get_queryset(self):
        """
        Filter projects by user.
        - Admin: All projects
        - User: Assigned projects
        - Anonymous: None (or All during migration phase if needed)
        """
        user = self.request.user
        if user.is_staff or user.is_superuser:
            return self._annotate_counts(
                Proyecto.objects.select_related('usuario', 'usuario__profile').prefetch_related('checks')
            ).order_by("nombre")
        if user.is_authenticated:
            return self._annotate_counts(
                Proyecto.objects.filter(usuario=user, fantasma=False)
                .select_related('usuario', 'usuario__profile')
            ).order_by("nombre")
        return Proyecto.objects.none()

    def perform_create(self, serializer):
        """Solo administracion da de alta proyectos: las ferrallas los
        reciben. Lo que se asigna a una ferralla espera a que ella lo acepte;
        sin ferralla, el proyecto es de la propia oficina."""
        if not _is_admin(self.request.user):
            raise PermissionDenied('Solo administración puede crear proyectos.')
        if 'usuario' not in serializer.validated_data:
            serializer.save(usuario=self.request.user, aceptado_por_ferralla_at=timezone.now())
        else:
            serializer.save()
        # Every new project starts with a copy of the master checklist
        # (api/office.py). Both creation paths (plain POST and
        # create-with-structure) go through here.
        from api.office import sembrar_checklist
        sembrar_checklist(serializer.instance)
        # Edificio y planta segun el nombre (OBRA[_B<bloque>]_P<planta>).
        from api.edificios import asignar_por_nombre
        asignar_por_nombre(serializer.instance)

    def perform_update(self, serializer):
        instance = serializer.instance
        fecha_montaje_anterior = instance.fecha_montaje
        if 'usuario' in serializer.validated_data:
            new_user = serializer.validated_data['usuario']
            new_user_id = getattr(new_user, 'id', None)
            if new_user_id != instance.usuario_id:
                if not _is_admin(self.request.user):
                    raise PermissionDenied(
                        'Solo un administrador puede cambiar la ferralla de un proyecto.'
                    )
                linked_groups = set(
                    instance.colas_grupos_mesas.exclude(
                        grupo_mesas__usuario_id=new_user_id
                    ).values_list('grupo_mesas__nombre', flat=True)
                )
                linked_groups.update(
                    instance.grupos_bastidor.filter(
                        asignado_a__isnull=False,
                    ).exclude(
                        asignado_a__usuario_id=new_user_id,
                    ).values_list('asignado_a__nombre', flat=True)
                )
                active_queue_locations = (
                    MesaQueueItem.objects.filter(
                        modulo__proyecto=instance,
                        status__in=ACTIVE_QUEUE_STATUSES,
                    )
                    .exclude(mesa__usuario_id=new_user_id)
                    .values_list('mesa__grupo__nombre', 'mesa__nombre')
                    .distinct()
                )
                linked_groups.update(
                    group_name or mesa_name
                    for group_name, mesa_name in active_queue_locations
                )
                if linked_groups:
                    names = ', '.join(sorted(linked_groups))
                    raise ValidationError({
                        'usuario': [
                            'No se puede cambiar la ferralla mientras el proyecto '
                            f'siga asignado a mesas de otra ferralla: {names}. '
                            'Retiralo primero desde Gestionar mesas.'
                        ]
                    })

        # Las etiquetas y el resumen de kilos los sube Moden.
        if not _is_admin(self.request.user) and {
            'etiquetas_archivo', 'resumen_kilos_archivo',
        } & set(serializer.validated_data):
            raise PermissionDenied('Las etiquetas y el resumen de kilos los sube Moden.')

        replaced_files = []
        for field_name in ('plano_archivo', 'despiece_archivo', 'etiquetas_archivo', 'resumen_kilos_archivo'):
            if field_name not in serializer.validated_data:
                continue
            current_file = getattr(serializer.instance, field_name)
            if current_file and current_file.name:
                replaced_files.append(current_file.name)

        # La fecha de montaje en obra es de la ferralla. Si la cambia (ya
        # tenia una), el admin ve la nota: cual era y cuando la cambio.
        nota_obra = {}
        if ('fecha_montaje_obra' in serializer.validated_data
                and not _is_admin(self.request.user)
                and instance.fecha_montaje_obra is not None
                and serializer.validated_data['fecha_montaje_obra'] != instance.fecha_montaje_obra):
            nota_obra = {
                'fecha_montaje_obra_anterior': instance.fecha_montaje_obra,
                'fecha_montaje_obra_cambiada_at': timezone.now(),
            }
        if ('usuario' in serializer.validated_data
                and getattr(serializer.validated_data['usuario'], 'id', None) != instance.usuario_id):
            # Pasa a otra ferralla: la nueva lo tiene que aceptar.
            nota_obra['aceptado_por_ferralla_at'] = None
        serializer.save(**nota_obra)
        # Edificio: si cambia de ferralla sale del de la anterior; si aun no
        # tiene, se deduce del nombre.
        from api.edificios import ajustar_a_ferralla
        ajustar_a_ferralla(serializer.instance)
        if serializer.instance.fecha_montaje != fecha_montaje_anterior:
            # Plazos relativos a D: los pasos pendientes siguen a la fecha nueva.
            from api.office import recalcular_fechas_checklist
            recalcular_fechas_checklist(serializer.instance)
        if replaced_files:
            transaction.on_commit(
                lambda: delete_unreferenced_storage_files(replaced_files),
                robust=True,
            )

    def perform_destroy(self, instance):
        if not _is_admin(self.request.user):
            raise PermissionDenied('Solo administración puede borrar proyectos.')
        media_snapshot = collect_project_media(instance)
        with transaction.atomic():
            instance.delete()
            transaction.on_commit(
                lambda: delete_project_media(media_snapshot),
                robust=True,
            )

    def _upsert_modulo_phase_detail(self, modulo, fase, fields):
        existing = DetalleModuloFase.objects.filter(modulo=modulo, fase=fase).first()
        payload = {
            'modulo': modulo.id,
            'fase': fase,
            **fields,
        }
        serializer = DetalleModuloFaseSerializer(
            instance=existing,
            data=payload,
            partial=bool(existing),
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return existing is None

    def _apply_module_fields(self, modulo, fields):
        updated_fields = []

        if 'ancho_cm' in fields and fields['ancho_cm'] not in [None, '']:
            modulo.ancho_cm = fields['ancho_cm']
            updated_fields.append('ancho_cm')

        raw_color = fields.get('codigos_color')
        if raw_color not in [None, '']:
            normalized = str(raw_color).lower().strip()
            # Pad to 8, replace any non-recognized char with 'x' (skip)
            normalized = ''.join(
                c if c in 'ygcvmox' else 'x' for c in normalized[:8]
            ).ljust(8, 'x')
            if normalized != modulo.codigos_color:
                modulo.codigos_color = normalized
                updated_fields.append('codigos_color')

        tipo_raw = fields.get('tipo_modulo')
        if tipo_raw not in [None, '']:
            tipo_canonical = _normalize_tipo_modulo(tipo_raw)
            if tipo_canonical and tipo_canonical != modulo.tipo_modulo:
                modulo.tipo_modulo = tipo_canonical
                updated_fields.append('tipo_modulo')

        num_bastidor = _num_bastidor(fields.get('num_bastidor'))
        if num_bastidor is not None and num_bastidor != modulo.num_bastidor:
            modulo.num_bastidor = num_bastidor
            updated_fields.append('num_bastidor')

        if updated_fields:
            modulo.save(update_fields=updated_fields)
            return True
        return False

    def _apply_technical_records(
        self,
        proyecto,
        normalized_records,
        target_module_ids=None,
    ):
        stats = {
            'processed': 0,
            'created': 0,
            'updated': 0,
            'skipped': 0,
            'errors': [],
        }
        target_ids = set(target_module_ids or [])

        for record in normalized_records:
            modulo, error = _resolve_modulo_for_record(
                proyecto,
                record['modulo_nombre'],
            )
            if error:
                stats['errors'].append(error)
                continue
            if modulo is None:
                if not target_ids:
                    stats['skipped'] += 1
                continue
            if target_ids and modulo.id not in target_ids:
                continue

            module_updated = self._apply_module_fields(
                modulo,
                record.get('module_fields', {}),
            )
            if not record['fields'] or not record['fase']:
                if module_updated:
                    stats['processed'] += 1
                    stats['updated'] += 1
                else:
                    stats['skipped'] += 1
                continue

            try:
                created = self._upsert_modulo_phase_detail(
                    modulo,
                    record['fase'],
                    record['fields'],
                )
                stats['processed'] += 1
                if created:
                    stats['created'] += 1
                else:
                    stats['updated'] += 1
            except Exception as exc:
                stats['errors'].append(
                    f'Error importando {modulo.nombre} '
                    f'{record["fase"]}: {str(exc)}'
                )

        return stats

    @action(detail=True, methods=['post'], url_path='archivo')
    def preparar_archivo(self, request, pk=None):
        """Enlace de descarga del .zip con todo el proyecto (paso 1 de archivar)."""
        from api import archivo as archivo_proyecto

        if not _is_admin(request.user):
            raise PermissionDenied('Solo la oficina puede archivar proyectos.')
        proyecto = self.get_object()
        motivos = archivo_proyecto.motivos_para_no_archivar(proyecto)
        if motivos:
            return Response({'detail': ' '.join(motivos)}, status=status.HTTP_400_BAD_REQUEST)
        token = archivo_proyecto.token_descarga(proyecto, request.user)
        return Response({
            'url': f'/api/proyectos/archivo-descarga/{token}/',
            'nombre': archivo_proyecto.nombre_zip(proyecto),
        })

    @action(
        detail=False, methods=['get'], url_path=r'archivo-descarga/(?P<token>[^/]+)',
        permission_classes=[permissions.AllowAny], authentication_classes=[],
    )
    def descargar_archivo(self, request, token=None):
        """El .zip, generado mientras se descarga. El enlace firmado sustituye
        al token de sesion: el navegador lo abre como una descarga normal."""
        from django.core import signing
        from django.http import StreamingHttpResponse
        from api import archivo as archivo_proyecto

        try:
            proyecto_id, usuario_id = archivo_proyecto.leer_token(token)
        except signing.BadSignature:
            return Response(
                {'detail': 'El enlace de descarga no es válido o ha caducado. Vuelve a pedirlo.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        usuario = User.objects.filter(pk=usuario_id, is_active=True).first()
        proyecto = Proyecto.objects.select_related('usuario').filter(pk=proyecto_id).first()
        if usuario is None or not _is_admin(usuario) or proyecto is None:
            return Response({'detail': 'Descarga no disponible.'}, status=status.HTTP_403_FORBIDDEN)
        if proyecto.archivado_at:
            return Response(
                {'detail': 'El proyecto ya está archivado: sus ficheros se borraron de la plataforma.'},
                status=status.HTTP_410_GONE,
            )
        respuesta = StreamingHttpResponse(
            archivo_proyecto.zip_en_streaming(proyecto, usuario), content_type='application/zip',
        )
        respuesta['Content-Disposition'] = f'attachment; filename="{archivo_proyecto.nombre_zip(proyecto)}"'
        # Que el nginx del frontend no lo acumule: ~1 GB por proyecto.
        respuesta['X-Accel-Buffering'] = 'no'
        respuesta['Cache-Control'] = 'no-store'
        return respuesta

    @action(detail=True, methods=['post'], url_path='aceptar')
    def aceptar(self, request, pk=None):
        """La ferralla acepta un proyecto nuevo: hasta entonces no sale en su
        dashboard ni se puede poner en mesa. Aceptar dos veces no cambia nada."""
        proyecto = self.get_object()
        if not _is_admin(request.user) and not _de_la_ferralla(request.user, proyecto):
            raise PermissionDenied('Solo la ferralla del proyecto puede aceptarlo.')
        if proyecto.fantasma:
            raise ValidationError({'detail': 'Un proyecto en estudio no se acepta: envíalo antes a la ferralla.'})
        if proyecto.aceptado_por_ferralla_at is None:
            proyecto.aceptado_por_ferralla_at = timezone.now()
            proyecto.save(update_fields=['aceptado_por_ferralla_at'])
        return Response(self.get_serializer(proyecto).data)

    @action(detail=True, methods=['post'], url_path='archivar')
    def archivar(self, request, pk=None):
        """Paso 2: con el .zip guardado, borra los ficheros y lo marca archivado."""
        from api import archivo as archivo_proyecto

        if not _is_admin(request.user):
            raise PermissionDenied('Solo la oficina puede archivar proyectos.')
        proyecto = self.get_object()
        if request.data.get('confirmado') is not True:
            return Response(
                {'detail': 'Confirma que tienes el archivo descargado y guardado.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        motivos = archivo_proyecto.motivos_para_no_archivar(proyecto)
        if motivos:
            return Response({'detail': ' '.join(motivos)}, status=status.HTTP_400_BAD_REQUEST)
        archivo_proyecto.archivar(proyecto, request.user)
        proyecto.refresh_from_db()
        return Response(self.get_serializer(proyecto).data)

    @action(detail=True, methods=['post'], url_path='copiar-de')
    def copiar_de(self, request, pk=None):
        """Planta tipo: este proyecto, aun sin modulos, copia los de otro con
        sus bastidores, presentaciones, base tecnica y despiece."""
        from api import copia_planta

        if not _is_admin(request.user):
            raise PermissionDenied('Solo la oficina puede copiar proyectos.')
        proyecto = self.get_object()
        try:
            origen = Proyecto.objects.filter(pk=int(request.data.get('origen'))).first()
        except (TypeError, ValueError):
            origen = None
        if origen is None:
            return Response({'detail': 'Elige el proyecto del que copiar.'}, status=status.HTTP_400_BAD_REQUEST)
        motivos = copia_planta.motivos_para_no_copiar(origen, proyecto)
        if motivos:
            return Response({'detail': ' '.join(motivos)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            modulos = copia_planta.copiar(origen, proyecto)
        except ValueError as exc:
            # Le han subido modulos mientras tanto.
            return Response({'detail': str(exc)}, status=status.HTTP_409_CONFLICT)
        for modulo in modulos:
            sync_new_module(modulo, assigned_by=request.user)
        proyecto.refresh_from_db()
        return Response(self.get_serializer(proyecto).data)

    @action(detail=True, methods=['get'])
    def plano(self, request, pk=None):
        """Plano de la planta desde la base tecnica, con el estado de modulos y bastidores."""
        from api.plano import plano

        datos = plano(self.get_object())
        if datos is None:
            return Response(
                {'detail': 'La base técnica de este proyecto no trae el plano.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(datos)

    @action(detail=True, methods=['get'], url_path='elementos-sueltos')
    def elementos_sueltos(self, request, pk=None):
        """Pestaña ELEMENTOS SUELTOS del despiece leida como tablas."""
        from urllib.parse import urlsplit
        from api.elementos_sueltos import fuente, leer_elementos_sueltos

        proyecto = self.get_object()
        archivo, hoja = fuente(proyecto)
        if archivo is None:
            return Response(
                {'detail': 'Este proyecto no tiene despiece en Excel.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        data = leer_elementos_sueltos(archivo, hoja)
        data['url'] = urlsplit(archivo.url).path
        return Response(data)

    @action(detail=True, methods=['get'], url_path='etiquetas')
    def etiquetas(self, request, pk=None):
        """Las etiquetas de los modulos: las que haya subido Moden o, sin
        ellas, el PDF generico de api/etiquetas.py (una por modulo)."""
        import os

        from django.http import FileResponse, HttpResponse
        from api.etiquetas import pdf_etiquetas

        proyecto = self.get_object()
        if proyecto.etiquetas_archivo:
            subido = proyecto.etiquetas_archivo
            try:
                subido.open('rb')
            except (FileNotFoundError, OSError):
                return Response({'detail': 'No se encuentra el fichero de etiquetas subido.'},
                                status=status.HTTP_404_NOT_FOUND)
            return FileResponse(subido, as_attachment=True, filename=os.path.basename(subido.name))
        respuesta = HttpResponse(pdf_etiquetas(proyecto), content_type='application/pdf')
        nombre = get_valid_filename(f'Etiquetas {proyecto.nombre}.pdf')
        respuesta['Content-Disposition'] = f'attachment; filename="{nombre}"'
        return respuesta

    @action(detail=True, methods=['get'], url_path='resumen-kilos')
    def resumen_kilos(self, request, pk=None):
        """El Excel del resumen de kilos leido como tablas (como los elementos sueltos)."""
        from urllib.parse import urlsplit
        from api.elementos_sueltos import leer_elementos_sueltos

        proyecto = self.get_object()
        if not proyecto.resumen_kilos_archivo:
            return Response({'detail': 'Este proyecto no tiene resumen de kilos.'},
                            status=status.HTTP_404_NOT_FOUND)
        data = leer_elementos_sueltos(proyecto.resumen_kilos_archivo)
        data['url'] = urlsplit(proyecto.resumen_kilos_archivo.url).path
        return Response(data)

    @action(detail=True, methods=['get'])
    def modulos(self, request, pk=None):
        """Get all modules for a project."""
        proyecto = self.get_object()
        modulos = _modules_with_reorder_data(
            proyecto.modulos.all()
        ).order_by('id')
        serializer = ModuloSerializer(modulos, many=True, context={'request': request})
        return Response(serializer.data)

    @staticmethod
    def _new_import_stats():
        return {
            'modulos': 0,
            'imagenes': 0,
            'detalles_fase': 0,
            'plano_cargado': False,
            'despiece_cargado': False,
            'base_tecnica_actualizada': False,
            'errors': [],
            'modulos_omitidos': 0,
            'module_errors': [],
        }

    @action(detail=True, methods=['get'])
    def queue(self, request, pk=None):
        """Get the module queue for a project."""
        proyecto = self.get_object()
        try:
            queue = proyecto.modulo_queue
            serializer = ModuloQueueSerializer(queue, context={'request': request})
            return Response(serializer.data)
        except ModuloQueue.DoesNotExist:
            return Response({'detail': 'No queue exists for this project'}, status=404)

    @action(detail=True, methods=['get'])
    def queue_items(self, request, pk=None):
        """Get the ordered queue items for a project."""
        proyecto = self.get_object()
        try:
            queue = proyecto.modulo_queue
            items = queue.items.select_related('modulo').all().order_by('position')
            serializer = ModuloQueueItemSerializer(items, many=True, context={'request': request})
            return Response(serializer.data)
        except ModuloQueue.DoesNotExist:
            return Response([])

    @staticmethod
    def _strict_module_import_errors(modulo_data, files):
        modulo_name = str(modulo_data.get('nombre') or '').strip() or 'Sin nombre'
        images = modulo_data.get('imagenes')
        errors = []
        if not str(modulo_data.get('nombre') or '').strip():
            errors.append('El modulo no tiene nombre.')
        if not isinstance(images, list) or not images:
            errors.append('No contiene imagenes.')
            return modulo_name, errors

        source_phases = set()
        phase_orders = set()
        for image_index, image_data in enumerate(images, start=1):
            if not isinstance(image_data, dict):
                errors.append(f'La imagen {image_index} no tiene una estructura valida.')
                continue
            filename = str(image_data.get('filename') or '').strip()
            phase = str(image_data.get('fase') or '').strip().upper()
            source_phase = str(image_data.get('source_phase') or '').strip().upper()
            order = image_data.get('orden')

            if source_phase not in {'INF', 'SD_S', 'SD_D', 'SUP'}:
                errors.append(f'La imagen {filename or image_index} no indica su carpeta de origen.')
            else:
                source_phases.add(source_phase)
            expected_phase = 'INFERIOR' if source_phase == 'INF' else 'SUPERIOR'
            if phase not in {'INFERIOR', 'SUPERIOR'}:
                errors.append(f'La imagen {filename or image_index} tiene una fase invalida.')
            elif source_phase and phase != expected_phase:
                errors.append(
                    f'La imagen {filename or image_index} no coincide con su carpeta {source_phase}.'
                )
            if not filename or filename not in files:
                errors.append(f'No se recibio el archivo {filename or image_index}.')
            elif getattr(files[filename], 'size', 0) <= 0:
                errors.append(f'El archivo {filename} esta vacio.')
            monitor_filename = str(image_data.get('monitor_filename') or '').strip()
            if monitor_filename:
                if monitor_filename not in files:
                    errors.append(f'No se recibio la imagen de monitor {monitor_filename}.')
                elif getattr(files[monitor_filename], 'size', 0) <= 0:
                    errors.append(f'La imagen de monitor {monitor_filename} esta vacia.')
            try:
                normalized_order = int(order)
                order_key = (phase, normalized_order)
                if normalized_order <= 0:
                    raise ValueError
                if order_key in phase_orders:
                    errors.append(f'El orden {normalized_order} esta repetido en {phase}.')
                phase_orders.add(order_key)
            except (TypeError, ValueError):
                errors.append(f'La imagen {filename or image_index} tiene un orden invalido.')

        for required_phase in ('INF', 'SUP'):
            if required_phase not in source_phases:
                errors.append(f'Falta la fase obligatoria {required_phase}.')
        return modulo_name, errors

    @action(detail=False, methods=['post'], url_path='create-with-structure')
    def create_with_structure(self, request):
        project_raw = request.data.get('project', '{}')
        try:
            project_data = json.loads(project_raw) if isinstance(project_raw, str) else project_raw
        except json.JSONDecodeError as exc:
            return Response(
                {'status': 'error', 'message': f'Datos del proyecto no validos: {exc}'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(project_data, dict):
            return Response(
                {'status': 'error', 'message': 'Los datos del proyecto no tienen una estructura valida.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = self.get_serializer(data=project_data)
        serializer.is_valid(raise_exception=True)
        cleanup_snapshot = None
        failure_response = None

        with transaction.atomic():
            self.perform_create(serializer)
            proyecto = serializer.instance
            try:
                import_response = self._import_structure_into_project(request, proyecto)
            except Exception:
                logger.exception(
                    'Unexpected error while creating project %s with its structure',
                    proyecto.pk,
                )
                cleanup_snapshot = collect_project_media(proyecto)
                transaction.set_rollback(True)
                failure_response = Response(
                    {
                        'status': 'error',
                        'message': (
                            'No se pudo completar la importacion. '
                            'El proyecto no fue guardado.'
                        ),
                        'stats': self._new_import_stats(),
                    },
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )
            else:
                raw_stats = (
                    import_response.data.get('stats', {})
                    if hasattr(import_response, 'data')
                    else {}
                )
                stats = self._new_import_stats()
                if isinstance(raw_stats, dict):
                    stats.update(raw_stats)
                if import_response.status_code >= 400 or stats.get('modulos', 0) <= 0:
                    cleanup_snapshot = collect_project_media(proyecto)
                    transaction.set_rollback(True)
                    message = (
                        import_response.data.get('message')
                        if hasattr(import_response, 'data')
                        else None
                    )
                    failure_response = Response(
                        {
                            'status': 'error',
                            'message': message or (
                                'No se creo ningun modulo valido. '
                                'El proyecto no fue guardado.'
                            ),
                            'stats': stats,
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

        if failure_response is not None:
            if cleanup_snapshot is not None:
                delete_project_media(cleanup_snapshot)
            return failure_response

        response_data = dict(import_response.data)
        response_data['project'] = self.get_serializer(serializer.instance).data
        return Response(response_data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='import-structure')
    def import_structure(self, request, pk=None):
        return self._import_structure_into_project(request, self.get_object())

    def _import_structure_into_project(self, request, proyecto):
        """
        Import project structure from uploaded folder data.
        Expects multipart form with:
        - 'modulos': JSON string with the module structure
        - image files referenced by filename in the modules JSON
        - optional 'plano_file' PDF and 'despiece_file' Excel
        """
        import os
        import json
        from django.conf import settings as django_settings
        
        # Get uploaded files
        files = request.FILES
        
        # Keep accepting the old nested payload during the rollout so a stale
        # browser tab cannot break an import. Nothing is persisted as a floor.
        modules_raw = request.data.get('modulos')
        legacy_payload = modules_raw is None
        if legacy_payload:
            modules_raw = request.data.get('plantas', '[]')
        if isinstance(modules_raw, str):
            try:
                parsed_structure = json.loads(modules_raw)
            except json.JSONDecodeError as e:
                return Response({
                    'status': 'error',
                    'message': f'La estructura de modulos no es JSON valido: {str(e)}'
                }, status=400)
        else:
            parsed_structure = modules_raw
        
        stats = self._new_import_stats()
        if not isinstance(parsed_structure, list):
            return Response({
                'status': 'error',
                'message': 'La estructura de modulos debe ser una lista.',
                'stats': stats,
            }, status=status.HTTP_400_BAD_REQUEST)

        legacy_project_data = {}
        if legacy_payload:
            modulos_data = []
            for legacy_group in parsed_structure:
                if not isinstance(legacy_group, dict):
                    continue
                modulos_data.extend(legacy_group.get('modulos') or [])
                legacy_project_data.setdefault(
                    'plano_filename', legacy_group.get('plano_filename')
                )
        else:
            modulos_data = parsed_structure

        print(
            f"[IMPORT] Proyecto {proyecto.id}: "
            f"{len(modulos_data)} modulos, {len(files)} archivos"
        )

        strict_validation = str(
            request.data.get('strict_validation', '')
        ).strip().lower() in {'1', 'true', 'yes', 'si'}
        # Subir en espera: la tanda abre bastidor nuevo y queda apartada de
        # las mesas hasta que la ferralla o Moden la suelten.
        subir_en_espera = str(
            request.data.get('en_espera', '')
        ).strip().lower() in {'1', 'true', 'yes', 'si'}
        grupos_antes = set(proyecto.grupos_bastidor.values_list('id', flat=True))

        def add_module_error(module_name, source_folder, errors):
            normalized_errors = [str(error) for error in errors if str(error).strip()]
            entry = {
                'module': str(module_name or 'Sin nombre'),
                'folder': str(source_folder or module_name or 'Sin nombre'),
                'errors': normalized_errors,
            }
            stats['module_errors'].append(entry)
            stats['modulos_omitidos'] += 1
            stats['errors'].extend(
                f"{entry['module']}: {error}" for error in normalized_errors
            )

        client_module_errors_raw = request.data.get('client_module_errors', '[]')
        client_errors_raw = request.data.get('client_errors', '[]')
        try:
            client_module_errors = (
                json.loads(client_module_errors_raw)
                if isinstance(client_module_errors_raw, str)
                else client_module_errors_raw
            )
            if isinstance(client_module_errors, list):
                for entry in client_module_errors:
                    if not isinstance(entry, dict):
                        continue
                    errors = entry.get('errors') or []
                    if isinstance(errors, str):
                        errors = [errors]
                    add_module_error(
                        entry.get('module'),
                        entry.get('folder'),
                        errors,
                    )
        except (TypeError, ValueError, json.JSONDecodeError):
            stats['errors'].append('No se pudo interpretar el informe local de modulos.')
        try:
            client_errors = (
                json.loads(client_errors_raw)
                if isinstance(client_errors_raw, str)
                else client_errors_raw
            )
            if isinstance(client_errors, list):
                stats['errors'].extend(str(error) for error in client_errors if str(error).strip())
        except (TypeError, ValueError, json.JSONDecodeError):
            stats['errors'].append('No se pudo interpretar el informe local de archivos.')
        created_modulos = []
        stored_technical_records = []
        stored_material_pieces = []
        incoming_technical_file = files.get('technical_file')
        incoming_technical_source_valid = False
        if incoming_technical_file:
            try:
                raw_records, stored_material_pieces = (
                    _load_technical_records_from_upload(
                        incoming_technical_file
                    )
                )
                stored_technical_records = _normalize_technical_records(
                    raw_records
                )
                if stored_technical_records:
                    incoming_technical_source_valid = True
                else:
                    stats['errors'].append(
                        'No se encontraron registros validos en la base tecnica'
                    )
            except Exception as exc:
                stats['errors'].append(
                    f'No se pudo leer la nueva base tecnica: {str(exc)}'
                )
        elif proyecto.fichero_datos_tecnicos:
            try:
                raw_records, stored_material_pieces = (
                    _load_project_technical_source(proyecto)
                )
                stored_technical_records = _normalize_technical_records(
                    raw_records
                )
            except Exception as exc:
                stats['errors'].append(
                    f'No se pudo reutilizar la base tecnica guardada: {str(exc)}'
                )
        existing_module_names = {
            _module_name_without_repeat_suffix(name).casefold()
            for name in proyecto.modulos.values_list('nombre', flat=True)
        }

        project_data = {
            'modulos': modulos_data,
            'plano_filename': legacy_project_data.get('plano_filename'),
        }

        for project_data in [project_data]:
            try:
                replaced_project_files = []
                for field_name, legacy_name, model_field, stats_field, label, extensions, kind in (
                    (
                        'plano_file',
                        project_data.get('plano_filename'),
                        proyecto.plano_archivo,
                        'plano_cargado',
                        'plano',
                        ('.pdf',),
                        'PDF',
                    ),
                    (
                        'despiece_file',
                        None,
                        proyecto.despiece_archivo,
                        'despiece_cargado',
                        'despiece',
                        EXCEL_EXTENSIONS,
                        'Excel',
                    ),
                ):
                    uploaded_file = files.get(field_name)
                    if not uploaded_file and legacy_name:
                        uploaded_file = files.get(legacy_name)
                    if not uploaded_file:
                        continue
                    uploaded_extension = os.path.splitext(uploaded_file.name)[1].lower()
                    if uploaded_extension not in extensions:
                        stats['errors'].append(f'El archivo de {label} debe ser un {kind}.')
                        continue
                    if model_field and model_field.name:
                        replaced_project_files.append(model_field.name)
                    model_field.save(uploaded_file.name, uploaded_file)
                    stats[stats_field] = True

                if replaced_project_files:
                    transaction.on_commit(
                        lambda file_names=tuple(replaced_project_files): (
                            delete_unreferenced_storage_files(file_names)
                        ),
                        robust=True,
                    )
                
                modulos_data = project_data.get('modulos', [])
                if not isinstance(modulos_data, list):
                    stats['errors'].append('La lista de modulos no es valida.')
                    continue
                for modulo_data in modulos_data:
                    modulo_name = 'Sin nombre'
                    source_folder = 'Sin nombre'
                    written_paths = []
                    module_media_directory = None
                    try:
                        if not isinstance(modulo_data, dict):
                            add_module_error(
                                'Sin nombre',
                                'Sin nombre',
                                ['La informacion del modulo no tiene una estructura valida.'],
                            )
                            continue
                        modulo_name = str(modulo_data.get('nombre') or '').strip() or 'Sin nombre'
                        source_folder = str(
                            modulo_data.get('source_folder') or modulo_name
                        )
                        if strict_validation:
                            _, validation_errors = self._strict_module_import_errors(
                                modulo_data,
                                files,
                            )
                            if validation_errors:
                                add_module_error(
                                    modulo_name,
                                    source_folder,
                                    validation_errors,
                                )
                                continue
                        canonical_name = _module_name_without_repeat_suffix(
                            modulo_name
                        ).casefold()
                        if canonical_name in existing_module_names:
                            add_module_error(
                                modulo_name,
                                source_folder,
                                ['El modulo ya existe en el proyecto.'],
                            )
                            continue

                        module_image_count = 0
                        module_detail_count = 0
                        module_warnings = []
                        with transaction.atomic():
                            modulo = Modulo.objects.create(
                                nombre=modulo_name,
                                ancho_cm=_extract_module_fields(
                                    _row_to_canonical_dict(modulo_data)
                                ).get('ancho_cm'),
                                proyecto=proyecto,
                                estado='PENDIENTE',
                                codigos_color=(
                                    modulo_data.get('codigos_color') or 'xxxxxxxx'
                                ).ljust(8, 'x')[:8],
                            )

                            imagenes_data = modulo_data.get('imagenes', [])
                            if not isinstance(imagenes_data, list):
                                raise ValueError('La lista de imagenes no es valida.')
                            for imagen_data in imagenes_data:
                                if not isinstance(imagen_data, dict):
                                    raise ValueError('Una imagen no tiene una estructura valida.')
                                filename = imagen_data.get('filename')
                                fase = imagen_data.get('fase', 'INFERIOR')
                                orden = imagen_data.get('orden', 1)
                                uploaded_file = files.get(filename)
                                if not uploaded_file:
                                    message = f'No se recibio el archivo {filename}.'
                                    if strict_validation:
                                        raise ValueError(message)
                                    module_warnings.append(message)
                                    continue

                                stored_filename = get_valid_filename(
                                    os.path.basename(str(filename))
                                )
                                media_path = os.path.join(
                                    'imagenes',
                                    str(proyecto.id),
                                    str(modulo.id),
                                )
                                full_path = os.path.join(
                                    django_settings.MEDIA_ROOT,
                                    media_path,
                                )
                                module_media_directory = full_path
                                os.makedirs(full_path, exist_ok=True)

                                file_path = os.path.join(full_path, stored_filename)
                                written_paths.append(file_path)
                                with open(file_path, 'wb+') as destination:
                                    for chunk in uploaded_file.chunks():
                                        destination.write(chunk)

                                url = f'/media/{media_path}/{stored_filename}'

                                # Imagen del monitor para el mismo paso (opcional).
                                url_monitor = None
                                monitor_filename = imagen_data.get('monitor_filename')
                                if monitor_filename:
                                    monitor_file = files.get(monitor_filename)
                                    if not monitor_file:
                                        message = f'No se recibio la imagen de monitor {monitor_filename}.'
                                        if strict_validation:
                                            raise ValueError(message)
                                        module_warnings.append(message)
                                    else:
                                        monitor_stored = get_valid_filename(
                                            os.path.basename(str(monitor_filename))
                                        )
                                        if monitor_stored == stored_filename:
                                            monitor_stored = f'monitor_{monitor_stored}'
                                        monitor_path = os.path.join(full_path, monitor_stored)
                                        written_paths.append(monitor_path)
                                        with open(monitor_path, 'wb+') as destination:
                                            for chunk in monitor_file.chunks():
                                                destination.write(chunk)
                                        url_monitor = f'/media/{media_path}/{monitor_stored}'

                                Imagen.objects.create(
                                    url=url,
                                    url_monitor=url_monitor,
                                    modulo=modulo,
                                    fase=fase,
                                    orden=orden,
                                    activo=True,
                                )
                                module_image_count += 1

                            detalles_fase_data = modulo_data.get('detalles_fase', [])
                            if not isinstance(detalles_fase_data, list):
                                raise ValueError('La lista de detalles tecnicos no es valida.')
                            for detalle_data in detalles_fase_data:
                                if not isinstance(detalle_data, dict):
                                    raise ValueError(
                                        'Un detalle tecnico no tiene una estructura valida.'
                                    )
                                fase = _normalize_phase(detalle_data.get('fase'))
                                if not fase:
                                    message = 'Detalle tecnico sin fase valida.'
                                    if strict_validation:
                                        raise ValueError(message)
                                    module_warnings.append(message)
                                    continue

                                detail_fields = _extract_detail_fields(
                                    _row_to_canonical_dict(detalle_data)
                                )
                                if detail_fields:
                                    self._upsert_modulo_phase_detail(
                                        modulo,
                                        fase,
                                        detail_fields,
                                    )
                                    module_detail_count += 1

                        created_modulos.append(modulo)
                        existing_module_names.add(canonical_name)
                        stats['modulos'] += 1
                        stats['imagenes'] += module_image_count
                        stats['detalles_fase'] += module_detail_count
                        stats['errors'].extend(
                            f'{modulo_name}: {warning}' for warning in module_warnings
                        )
                    except Exception as exc:
                        for file_path in written_paths:
                            try:
                                if os.path.isfile(file_path):
                                    os.remove(file_path)
                            except OSError:
                                pass
                        if module_media_directory:
                            try:
                                os.rmdir(module_media_directory)
                            except OSError:
                                pass
                        add_module_error(
                            modulo_name,
                            source_folder,
                            [f'No se pudo guardar: {exc}'],
                        )
            except Exception as e:
                stats['errors'].append(f"Error preparando el proyecto: {str(e)}")

        technical_stats = self._apply_technical_records(
            proyecto,
            stored_technical_records,
            target_module_ids=[modulo.id for modulo in created_modulos],
        )
        stats['detalles_fase'] += technical_stats['processed']
        stats['errors'].extend(technical_stats['errors'])

        if (
            incoming_technical_source_valid
            and not technical_stats['errors']
        ):
            _replace_project_technical_source(
                proyecto,
                incoming_technical_file,
            )
            stats['base_tecnica_actualizada'] = True

        if stored_material_pieces and created_modulos:
            _persist_materiales_pieces(proyecto, stored_material_pieces)

        if created_modulos:
            # Technical records are resolved through fresh ORM instances. Reload
            # the created batch so grouping uses the widths/types just persisted
            # instead of the empty values held by the original create() objects.
            created_ids = [modulo.id for modulo in created_modulos]
            refreshed_by_id = {
                modulo.id: modulo
                for modulo in Modulo.objects.filter(id__in=created_ids)
                .select_related('proyecto')
                .prefetch_related('detalles_fase')
            }
            created_modulos = [
                refreshed_by_id[modulo_id]
                for modulo_id in created_ids
                if modulo_id in refreshed_by_id
            ]

        if (
            created_modulos
            and not proyecto.datos_tecnicos_importados
            and technical_stats['processed'] > 0
            and not technical_stats['errors']
        ):
            grupos_creados = _persist_bastidor_groups(proyecto)
            if grupos_creados > 0:
                proyecto.datos_tecnicos_importados = True
                proyecto.save(update_fields=['datos_tecnicos_importados'])
        else:
            for index, modulo in enumerate(created_modulos):
                _assign_modulo_to_group_on_create(
                    modulo,
                    force_new_group=(subir_en_espera and index == 0),
                )
        if subir_en_espera and created_modulos:
            GrupoBastidor.objects.filter(
                proyecto=proyecto,
            ).exclude(id__in=grupos_antes).update(en_espera=True)
            for modulo in created_modulos:
                modulo.refresh_from_db(fields=['grupo_bastidor'])
        # Existing mesa queues discover imported modules automatically.
        # This is incremental and never rebuilds work already in progress.
        for modulo in created_modulos:
            sync_new_module(modulo, assigned_by=request.user)
        
        return Response({
            'status': 'ok',
            'proyecto_id': proyecto.id,
            'stats': stats
        })

    @action(detail=True, methods=['post'], url_path='recalcular-bastidores')
    @transaction.atomic
    def recalcular_bastidores(self, request, pk=None):
        """Recalcula los GrupoBastidor del proyecto con la estrategia indicada.

        Body: {"estrategia": "SECUENCIAL" | "AISLAR_CENTRAL_GIRADO"}

        - Bloquea si hay modulos no-PENDIENTE para no descalibrar la cola
          operativa (anclajes inferior_hecho / fotos SUP en proceso).
        - Borra los grupos existentes y los rehace desde cero. El campo
          grupo_bastidor.asignado_a se libera por SET_NULL automaticamente.
        - Replanifica cualquier GrupoMesas en cola con este proyecto.
        """
        if not _is_admin(request.user):
            return Response({'detail': 'Solo admin puede recalcular bastidores.'},
                            status=status.HTTP_403_FORBIDDEN)

        proyecto = self.get_object()
        estrategia = (request.data.get('estrategia') or '').upper()
        if estrategia not in ('SECUENCIAL', 'AISLAR_CENTRAL_GIRADO'):
            return Response(
                {'detail': "estrategia debe ser 'SECUENCIAL' o 'AISLAR_CENTRAL_GIRADO'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not proyecto.datos_tecnicos_importados:
            return Response(
                {'detail': 'Importa primero los datos tecnicos del proyecto.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        project_modules = list(proyecto.modulos.all())
        started = module_fabrication_started_map(project_modules)
        bloqueantes = [
            modulo.nombre
            for modulo in project_modules
            if not started[modulo.id][0]
        ]
        if bloqueantes:
            return Response(
                {
                    'detail': (
                        'No se puede recalcular: hay modulos que ya no estan pendientes. '
                        'Reinicialos o termina su fabricacion antes de recalcular.'
                    ),
                    'modulos_bloqueantes': bloqueantes[:30],
                    'total_bloqueantes': len(bloqueantes),
                },
                status=status.HTTP_409_CONFLICT,
            )

        proyecto.estrategia_bastidor = estrategia
        proyecto.save(update_fields=['estrategia_bastidor'])

        proyecto.grupos_bastidor.all().delete()

        modulos = list(
            proyecto.modulos.select_related('proyecto').prefetch_related('detalles_fase')
        )
        grouped = _build_bastidor_groups(proyecto, modulos, estrategia=estrategia)
        for indice, (modulos_in_group, nombre) in enumerate(
            zip(grouped, _nombres_bastidores(grouped)), start=1,
        ):
            grupo = GrupoBastidor.objects.create(
                proyecto=proyecto, indice=indice, nombre=nombre,
            )
            for orden, m in enumerate(modulos_in_group, start=1):
                proyecto.modulos.filter(id=m.id).update(
                    grupo_bastidor=grupo, orden_intra=orden,
                )

        # Replan colas operativas afectadas (mismo patron que import).
        grupos_mesas_afectados = list(
            GrupoMesas.objects.filter(
                proyectos_cola__proyecto=proyecto,
            ).distinct()
        )
        if grupos_mesas_afectados:
            grupo_vs = GrupoMesasViewSet()
            for grupo_m in grupos_mesas_afectados:
                entries = list(
                    grupo_m.proyectos_cola
                    .select_related('proyecto')
                    .order_by('orden', 'id')
                )
                for entry in entries:
                    try:
                        grupo_vs._build_group_plan(
                            grupo_m, entry.proyecto, request.user, append_mode=True,
                        )
                    except Exception:
                        pass
                reconcile_superior_queue_for_group(grupo_m)
                grupo_vs._sync_proyecto_actual(grupo_m)

        grupos = _grupos_with_reorder_data(
            proyecto.grupos_bastidor.all()
        ).order_by('indice')
        return Response({
            'status': 'ok',
            'estrategia': estrategia,
            'grupos': GrupoBastidorSerializer(grupos, many=True).data,
        })

    @action(detail=True, methods=['post'], url_path='import-technical-data')
    def import_technical_data(self, request, pk=None):
        """
        Importa datos tecnicos por modulo y fase desde JSON, CSV o SQLite.
        Soporta dos formatos:
        - una fila por fase con columnas modulo + fase + campos
        - una fila por modulo con columnas prefijadas inf_/sup_
        - una base SQLite con tabla resumen por modulo
        """
        proyecto = self.get_object()
        initial_import = not proyecto.datos_tecnicos_importados

        technical_file = request.FILES.get('technical_file')
        raw_records = request.data.get('records')

        materiales_pieces = []
        try:
            if technical_file:
                records, materiales_pieces = _load_technical_records_from_upload(technical_file)
            elif isinstance(raw_records, str):
                records = _flatten_json_technical_data(json.loads(raw_records))
            elif raw_records:
                records = _flatten_json_technical_data(raw_records)
            else:
                raise ValidationError('Debes enviar technical_file o records')
        except json.JSONDecodeError as exc:
            raise ValidationError(f'JSON invalido: {str(exc)}')

        normalized_records = _normalize_technical_records(records)
        stats = self._apply_technical_records(proyecto, normalized_records)

        if not normalized_records:
            stats['errors'].append('No se encontraron registros validos para importar')

        stats['materiales'] = _persist_materiales_pieces(proyecto, materiales_pieces)
        source_updated = False
        if technical_file and not stats['errors']:
            _replace_project_technical_source(proyecto, technical_file)
            source_updated = True

        grupos_creados = 0
        if initial_import and stats['processed'] > 0 and not stats['errors']:
            grupos_creados = _persist_bastidor_groups(proyecto)
            if grupos_creados > 0:
                proyecto.datos_tecnicos_importados = True
                proyecto.save(update_fields=['datos_tecnicos_importados'])

                # Auto-replan: cualquier grupo de mesas con este proyecto
                # ya en cola debe replanificar para recoger los modulos
                # recien creados (antes hacia falta pulsar 'Planificar
                # ahora' a mano).
                grupos_mesas_afectados = list(
                    GrupoMesas.objects.filter(
                        proyectos_cola__proyecto=proyecto,
                    ).distinct()
                )
                grupo_vs = GrupoMesasViewSet()
                for grupo_m in grupos_mesas_afectados:
                    entries = list(
                        grupo_m.proyectos_cola
                        .select_related('proyecto')
                        .order_by('orden', 'id')
                    )
                    for entry in entries:
                        try:
                            grupo_vs._build_group_plan(
                                grupo_m, entry.proyecto, request.user, append_mode=True,
                            )
                        except Exception:
                            # No interrumpir el import si el replan
                            # falla en algun grupo concreto.
                            pass
                    reconcile_superior_queue_for_group(grupo_m)
                    grupo_vs._sync_proyecto_actual(grupo_m)

        stats['grupos_bastidor'] = grupos_creados
        stats['base_actualizada'] = source_updated

        return Response({
            'status': 'ok',
            'proyecto_id': proyecto.id,
            'stats': stats,
        })

    @action(detail=True, methods=['get', 'post'], url_path='incidencias-orden')
    def incidencias_orden(self, request, pk=None):
        """GET: incidencias por las que se ha cambiado el orden de los
        bastidores (lo mira Moden en el admin). POST {texto}: la ferralla
        cuenta qué ha pasado antes de poder ordenar; devuelve la incidencia,
        cuyo id acompaña a cada reorder."""
        proyecto = self.get_object()
        if request.method == 'GET':
            return Response([
                _incidencia_orden_data(i)
                for i in proyecto.incidencias_orden.select_related('usuario', 'grupo_mesas')
            ])
        if not (_is_admin(request.user) or _de_la_ferralla(request.user, proyecto)):
            return Response({'detail': 'No puedes ordenar bastidores de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        texto = _texto_incidencia_orden(request)
        if texto is None:
            return Response({'detail': INCIDENCIA_ORDEN_SIN_TEXTO}, status=status.HTTP_400_BAD_REQUEST)
        incidencia = IncidenciaOrden.objects.create(
            tipo=IncidenciaOrdenTipo.BASTIDORES,
            proyecto=proyecto,
            usuario=request.user,
            texto=texto,
        )
        return Response(_incidencia_orden_data(incidencia), status=status.HTTP_201_CREATED)

    @staticmethod
    def _hojas_incidencias(proyecto, user):
        return [
            _hoja_incidencias_data(hoja, user)
            for hoja in proyecto.hojas_incidencias.select_related('subido_por')
        ]

    @action(detail=True, methods=['get', 'post'], url_path='hojas-incidencias')
    def hojas_incidencias(self, request, pk=None):
        """Hojas que firma el supervisor al terminar los modulos, escaneadas en
        PDF. GET: la lista, la mas nueva primero. POST multipart con uno o
        varios ``archivos``: las sube la ferralla del proyecto o Moden;
        devuelve la lista."""
        proyecto = self.get_object()
        if request.method == 'GET':
            return Response(self._hojas_incidencias(proyecto, request.user))
        if not (_is_admin(request.user) or _de_la_ferralla(request.user, proyecto)):
            return Response({'detail': 'No puedes subir hojas a un proyecto de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        if proyecto.archivado_at:
            return Response({'detail': 'El proyecto está archivado: ya no se le pueden añadir hojas.'},
                            status=status.HTTP_400_BAD_REQUEST)
        archivos = request.FILES.getlist('archivos') or request.FILES.getlist('archivo')
        if not archivos:
            return Response({'detail': 'Adjunta el PDF de las hojas escaneadas.'},
                            status=status.HTTP_400_BAD_REQUEST)
        errores = [error for error in map(_error_hoja_incidencias, archivos) if error]
        if errores:
            return Response({'detail': ' '.join(errores)}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            for archivo in archivos:
                HojaIncidencias.objects.create(
                    proyecto=proyecto, archivo=archivo, nombre_original=archivo.name[:255],
                    tamano=archivo.size, subido_por=request.user,
                )
        return Response(self._hojas_incidencias(proyecto, request.user), status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['delete'], url_path=r'hojas-incidencias/(?P<hoja_id>\d+)')
    def borrar_hoja_incidencias(self, request, pk=None, hoja_id=None):
        proyecto = self.get_object()
        hoja = proyecto.hojas_incidencias.select_related('subido_por').filter(pk=hoja_id).first()
        if hoja is None:
            return Response({'detail': 'Esta hoja ya no existe.'}, status=status.HTTP_404_NOT_FOUND)
        if not _hoja_incidencias_data(hoja, request.user)['puede_borrar']:
            return Response({'detail': 'Solo la puede borrar quien la subió o Moden.'},
                            status=status.HTTP_403_FORBIDDEN)
        fichero = hoja.archivo.name
        with transaction.atomic():
            hoja.delete()
            transaction.on_commit(lambda: delete_unreferenced_storage_files([fichero]), robust=True)
        return Response(self._hojas_incidencias(proyecto, request.user))

    @action(detail=True, methods=['get', 'put', 'delete'], url_path='camiones')
    def camiones(self, request, pk=None):
        """Camiones del forjado (api/acopio.py). GET: los guardados y lo que
        queda por defecto (de 4 en 4), cada uno con su dia en el reparto de la
        ferralla. PUT {camiones: [{fecha, fecha_fija, bastidores, enviado}]}:
        los sustituye todos, en orden de bastidor; solo guarda el dia de los
        puestos a mano (``fecha_fija``) y de los enviados, los demas siguen el
        reparto. Ninguno sale despues del montaje. DELETE: vuelve al reparto
        en los dias justos (borra los ``dias_envio``), salvo los ya enviados. Los mueve la ferralla del forjado; por ahora
        tambien Moden."""
        from api.acopio import BASTIDORES_POR_CAMION, camiones_del_proyecto
        from api.planning import fecha_de_montaje

        proyecto = self.get_object()
        if request.method == 'GET':
            return Response(camiones_del_proyecto(proyecto))
        if not (_is_admin(request.user) or _de_la_ferralla(request.user, proyecto)):
            return Response({'detail': 'No puedes mover los camiones de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        if proyecto.archivado_at:
            return Response({'detail': 'El proyecto está archivado.'}, status=status.HTTP_400_BAD_REQUEST)
        if request.method == 'DELETE':
            with transaction.atomic():
                # Los enviados se quedan, primeros en orden; lo demas sigue el reparto detras.
                enviados = list(proyecto.camiones.filter(enviado=True).order_by('fecha', 'orden'))
                proyecto.camiones.all().delete()
                Camion.objects.bulk_create([
                    Camion(proyecto=proyecto, orden=orden, fecha=c.fecha, bastidores=c.bastidores,
                           enviado=True, enviado_at=c.enviado_at)
                    for orden, c in enumerate(enviados, start=1)
                ])
                if proyecto.dias_envio is not None:
                    # update(): sin las senales de guardar un proyecto.
                    Proyecto.objects.filter(pk=proyecto.pk).update(dias_envio=None)
                    proyecto.dias_envio = None
            return Response(camiones_del_proyecto(proyecto))

        filas = request.data.get('camiones') if isinstance(request.data, dict) else None
        if not isinstance(filas, list) or not filas or len(filas) > 100:
            return Response({'detail': 'Envía {camiones: [{fecha, bastidores, enviado}]}.'},
                            status=status.HTTP_400_BAD_REQUEST)
        hoy = timezone.localdate()
        montaje = fecha_de_montaje(proyecto)
        antes = {c.orden: c for c in proyecto.camiones.all()}
        nuevos = []
        for orden, fila in enumerate(filas, start=1):
            try:
                cuantos = int(fila.get('bastidores'))
                enviado = bool(fila.get('enviado'))
                # Sin decir, el dia es fijo (como antes de que hubiera reparto).
                fija = bool(fila.get('fecha_fija', True))
                fecha = date.fromisoformat(str(fila.get('fecha'))) if fija or enviado else None
            except (AttributeError, TypeError, ValueError):
                return Response({'detail': f'El camión {orden} necesita una fecha y sus bastidores.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if not 1 <= cuantos <= BASTIDORES_POR_CAMION:
                return Response({'detail': f'Un camión lleva de 1 a {BASTIDORES_POR_CAMION} bastidores.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if enviado and fecha > hoy:
                return Response({'detail': f'El camión {orden} no puede estar enviado el {fecha:%d/%m}: aún no ha llegado ese día.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if fecha is not None and not enviado and montaje is not None and fecha > montaje:
                return Response({'detail': f'Ningún camión puede salir después del montaje ({montaje:%d/%m}).'},
                                status=status.HTTP_400_BAD_REQUEST)
            anterior = antes.get(orden)
            nuevos.append(Camion(
                proyecto=proyecto, orden=orden, fecha=fecha, bastidores=cuantos, enviado=enviado,
                enviado_at=(anterior.enviado_at if anterior and anterior.enviado else timezone.now()) if enviado else None,
            ))
        with transaction.atomic():
            proyecto.camiones.all().delete()
            Camion.objects.bulk_create(nuevos)
        return Response(camiones_del_proyecto(proyecto))

    @action(detail=True, methods=['get'], url_path='lista-materiales')
    def lista_materiales(self, request, pk=None):
        """Aggregated materials list for a single project."""
        proyecto = self.get_object()
        return Response({
            'proyecto_id': proyecto.id,
            'proyecto_nombre': proyecto.nombre,
            'renglones': _compute_lista_materiales_proyecto(proyecto),
        })

    @action(detail=True, methods=['patch'], url_path=r'lista-materiales/(?P<clave>[\w-]+)')
    def lista_materiales_toggle(self, request, pk=None, clave=None):
        """Toggle the 'informado' check for one row of a project's materials list.
        Marking sets origen='PROYECTO'; unmarking clears origen, regardless of
        what set it (a manual unmark from the per-project view is always honored)."""
        proyecto = self.get_object()
        informado = bool(request.data.get('informado'))
        mi, _ = MaterialInformado.objects.get_or_create(
            proyecto=proyecto,
            clave_material=clave,
        )
        mi.informado = informado
        mi.origen = MaterialOrigenCheck.PROYECTO if informado else None
        mi.fecha_marcado = timezone.now() if informado else None
        mi.save()

        renglones = _compute_lista_materiales_proyecto(proyecto)
        actualizado = next((r for r in renglones if r['clave'] == clave), None)
        if actualizado is None:
            return Response(
                {'detail': f'La clave {clave} no aparece en la lista del proyecto.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(actualizado)


# =============================================================================
# MATERIALS LIST helpers
# =============================================================================

_COLOR_CHARS = {
    'y': ('yellow', 'amarilla'),
    'g': ('green', 'verde'),
    'c': ('cyan', 'cian'),
    'v': ('violet', 'violeta'),
    'm': ('magenta', 'magenta'),
    'o': ('orange', 'naranja'),
}

# 0.25 m of color ribbon per mark, only on the SUPERIOR phase (matches the
# heuristic in DetalleModuloFase.dificultad_calculada).
_RIBBON_M_PER_MARK = 0.25

# Coarse grouping for the UI: consumibles (externals: ribbons, brackets,
# spray cans), barras (rebar + welded mesh), elementos (built pieces).
_GRUPO_CONSUMIBLES = 'consumibles'
_GRUPO_BARRAS = 'barras'
_GRUPO_ELEMENTOS = 'elementos'

# 1 spray can covers ~20 modules (rough estimate, may be tuned later).
_MODULOS_PER_SPRAY = 20

_MALLAZO_TIPO_MAP = {
    'CENTRAL': {
        Fase.INFERIOR: '1',
        Fase.SUPERIOR: '1',
    },
    'CENTRAL_GIRADO': {
        Fase.INFERIOR: '1',
        Fase.SUPERIOR: '1',
    },
    'LADO_LARGO': {
        Fase.INFERIOR: '2',
        Fase.SUPERIOR: '6',
    },
    'LADO_CORTO': {
        Fase.INFERIOR: '1',
        Fase.SUPERIOR: '7',
    },
    'ESQUINA': {
        Fase.INFERIOR: '2',
        Fase.SUPERIOR: '7',
    },
}


def _get_mallazo_tipo(modulo, fase):
    tipo_modulo = _normalize_tipo_modulo(getattr(modulo, 'tipo_modulo', ''))
    return _MALLAZO_TIPO_MAP.get(tipo_modulo, {}).get(fase)


def _compute_lista_materiales_proyecto(proyecto):
    """Aggregate one project's MaterialPieza rows + constants (mallazo,
    pieza bastidor, color ribbon, white spray) into materials-list rows.

    A row's `pendiente` is the portion of `total` that hasn't been consumed
    yet — i.e. it belongs to a (modulo, capa) whose `<capa>_hecho` flag is
    still False. For ribbons, only SUPERIOR is considered consumed. For
    the spray (rough 1/20 modules estimate), a module counts as consumed
    once both phases are done.
    """
    import math

    modulos = list(
        proyecto.modulos.all().only(
            'id', 'nombre', 'inferior_hecho', 'superior_hecho', 'codigos_color',
            'tipo_modulo',
        )
    )

    pieces = list(
        MaterialPieza.objects.filter(
            proyecto=proyecto, modulo__isnull=False,
        ).select_related('modulo')
    )
    detalles_fase = []
    if not pieces:
        detalles_fase = list(
            DetalleModuloFase.objects.filter(
                modulo__proyecto=proyecto,
            ).select_related('modulo')
        )

    informados = {
        mi.clave_material: mi
        for mi in MaterialInformado.objects.filter(proyecto=proyecto)
    }

    acc = {}

    def _add(clave, etiqueta, unidad, total_qty, pendiente_qty, agrupable, grupo):
        e = acc.get(clave)
        if e is None:
            acc[clave] = {
                'etiqueta': etiqueta,
                'unidad': unidad,
                'total': 0.0,
                'pendiente': 0.0,
                'agrupable': agrupable,
                'grupo': grupo,
            }
            e = acc[clave]
        e['total'] += float(total_qty)
        e['pendiente'] += float(pendiente_qty)

    for p in pieces:
        capa_hecha = (
            p.modulo.inferior_hecho
            if p.capa == Fase.INFERIOR
            else p.modulo.superior_hecho
        )
        long_total = float(p.longitud)
        long_pendiente = 0.0 if capa_hecha else long_total

        if p.tipo in (MaterialTipo.REFUERZO, MaterialTipo.BARRA_SOLAPE):
            _add(
                f'refuerzo_d{p.subtipo}',
                f'Refuerzo Ø{p.subtipo}',
                'm', long_total, long_pendiente, True, _GRUPO_BARRAS,
            )
        elif p.tipo == MaterialTipo.ZUNCHO:
            _add(
                f'zuncho_{p.subtipo.lower()}',
                f'Zuncho {p.subtipo}',
                'm', long_total, long_pendiente, False, _GRUPO_ELEMENTOS,
            )
        elif p.tipo == MaterialTipo.SEPARADOR:
            _add(
                f'separador_a{p.subtipo}',
                f'Separador {p.subtipo} cm',
                'm', long_total, long_pendiente, True, _GRUPO_ELEMENTOS,
            )
        elif p.tipo == MaterialTipo.PUNZO:
            _add(
                f'punzo_{p.subtipo.lower()}',
                f'Punzo {p.subtipo}',
                'm', long_total, long_pendiente, False, _GRUPO_ELEMENTOS,
            )

    if not pieces:
        # Compatibilidad con la fuente historica: muchos .db solo traen la
        # tabla `resumen`, que ya queda persistida en DetalleModuloFase pero
        # no permite reconstruir piezas/subtipos exactos. En ese caso
        # mostramos renglones genericos por tipo para no dejar la lista vacia.
        for detalle in detalles_fase:
            modulo = detalle.modulo
            fase = detalle.fase
            fase_hecha = (
                modulo.inferior_hecho
                if fase == Fase.INFERIOR
                else modulo.superior_hecho
            )

            def _meters(value):
                if value in [None, '']:
                    return 0.0
                try:
                    return float(value)
                except (TypeError, ValueError):
                    return 0.0

            metros_ref = _meters(detalle.metros_refuerzos)
            if metros_ref > 0:
                etiqueta = (
                    'Refuerzo inferior'
                    if fase == Fase.INFERIOR
                    else 'Refuerzo superior'
                )
                clave = (
                    'refuerzo_resumen_inf'
                    if fase == Fase.INFERIOR
                    else 'refuerzo_resumen_sup'
                )
                _add(
                    clave,
                    etiqueta,
                    'm',
                    metros_ref,
                    0.0 if fase_hecha else metros_ref,
                    False,
                    _GRUPO_BARRAS,
                )

            if fase == Fase.INFERIOR:
                metros_zun = _meters(detalle.metros_zunchos)
                if metros_zun > 0:
                    _add(
                        'zuncho_resumen',
                        'Zuncho',
                        'm',
                        metros_zun,
                        0.0 if fase_hecha else metros_zun,
                        False,
                        _GRUPO_ELEMENTOS,
                    )

                metros_sep = _meters(detalle.metros_separadores)
                if metros_sep > 0:
                    _add(
                        'separador_resumen',
                        'Separador',
                        'm',
                        metros_sep,
                        0.0 if fase_hecha else metros_sep,
                        False,
                        _GRUPO_ELEMENTOS,
                    )

                metros_pun = _meters(detalle.metros_punzos)
                if metros_pun > 0:
                    _add(
                        'punzo_resumen',
                        'Punzonamiento',
                        'm',
                        metros_pun,
                        0.0 if fase_hecha else metros_pun,
                        False,
                        _GRUPO_ELEMENTOS,
                    )

    for m in modulos:
        tipo_inf = _get_mallazo_tipo(m, Fase.INFERIOR)
        if tipo_inf:
            _add(
                f'mallazo_tipo_{tipo_inf}',
                f'Mallazo TIPO {tipo_inf}',
                'ud',
                1,
                0 if m.inferior_hecho else 1,
                True,
                _GRUPO_BARRAS,
            )
        else:
            _add('mallazo_inf', 'Mallazo inferior', 'ud',
                 1, 0 if m.inferior_hecho else 1, True, _GRUPO_BARRAS)

        tipo_sup = _get_mallazo_tipo(m, Fase.SUPERIOR)
        if tipo_sup:
            _add(
                f'mallazo_tipo_{tipo_sup}',
                f'Mallazo TIPO {tipo_sup}',
                'ud',
                1,
                0 if m.superior_hecho else 1,
                True,
                _GRUPO_BARRAS,
            )
        else:
            _add('mallazo_sup', 'Mallazo superior', 'ud',
                 1, 0 if m.superior_hecho else 1, True, _GRUPO_BARRAS)
        _add('pieza_bastidor_inf', 'Pieza bastidor inferior', 'ud',
             4, 0 if m.inferior_hecho else 4, True, _GRUPO_CONSUMIBLES)
        _add('pieza_bastidor_sup', 'Pieza bastidor superior', 'ud',
             4, 0 if m.superior_hecho else 4, True, _GRUPO_CONSUMIBLES)

        if m.codigos_color:
            consumed = m.superior_hecho
            for ch in m.codigos_color:
                color = _COLOR_CHARS.get(ch)
                if color is None:
                    continue
                color_id, color_label = color
                _add(
                    f'cinta_{color_id}',
                    f'Cinta {color_label}',
                    'm',
                    _RIBBON_M_PER_MARK,
                    0.0 if consumed else _RIBBON_M_PER_MARK,
                    True, _GRUPO_CONSUMIBLES,
                )

    # White spray paint: 1 can covers ~20 modules (project-wide constant).
    # A module counts toward the consumed side once both phases are done.
    n_modulos = len(modulos)
    if n_modulos > 0:
        n_pendientes = sum(
            1 for m in modulos
            if not (m.inferior_hecho and m.superior_hecho)
        )
        total_botes = math.ceil(n_modulos / _MODULOS_PER_SPRAY)
        pendiente_botes = math.ceil(n_pendientes / _MODULOS_PER_SPRAY)
        _add('spray_blanco', 'Spray blanco', 'ud',
             total_botes, pendiente_botes, True, _GRUPO_CONSUMIBLES)

    renglones = []
    for clave, data in acc.items():
        mi = informados.get(clave)
        renglones.append({
            'clave': clave,
            'etiqueta': data['etiqueta'],
            'unidad': data['unidad'],
            'total': round(data['total'], 4),
            'pendiente': round(data['pendiente'], 4),
            'informado': mi.informado if mi else False,
            'origen': mi.origen if mi else None,
            'agrupable': data['agrupable'],
            'grupo': data['grupo'],
        })

    renglones.sort(key=lambda r: r['etiqueta'])
    return renglones


def _proyectos_activos_for_user(user):
    """Projects that exist and aren't fully completed (at least one module
    not in COMPLETADO/CERRADO)."""
    if user.is_staff or user.is_superuser:
        qs = Proyecto.objects.all()
    else:
        qs = Proyecto.objects.filter(usuario=user, fantasma=False)

    return qs.filter(
        modulos__estado__in=[ModuloEstado.PENDIENTE, ModuloEstado.EN_PROGRESO]
    ).distinct()


def _compute_lista_materiales_general(proyectos):
    """Aggregate materials lists across multiple projects.

    Returns a dict with two blocks:
      - `agrupados`: rows whose clave is shareable across projects
        (refuerzos, separadores, mallazo, pieza bastidor, cinta, spray),
        summed.
      - `por_proyecto`: rows whose clave is project-specific (zunchos and
        punzos — same code can mean different things between projects),
        listed under each project as a subsection.
    """
    agrupables_acc = {}      # clave -> { etiqueta, unidad, total, pendiente, informado_total, todos_marcados, proyectos_count, grupo }
    por_proyecto_acc = []    # [{ proyecto_id, proyecto_nombre, renglones: [...] }]

    for proyecto in proyectos:
        renglones = _compute_lista_materiales_proyecto(proyecto)
        especificos = []
        for r in renglones:
            if r['agrupable']:
                e = agrupables_acc.get(r['clave'])
                if e is None:
                    agrupables_acc[r['clave']] = {
                        'etiqueta': r['etiqueta'],
                        'unidad': r['unidad'],
                        'grupo': r['grupo'],
                        'total': 0.0,
                        'pendiente': 0.0,
                        'informado_total': 0.0,
                        'proyectos_count': 0,
                        'todos_marcados': True,
                    }
                    e = agrupables_acc[r['clave']]
                e['total'] += r['total']
                e['pendiente'] += r['pendiente']
                e['proyectos_count'] += 1
                if r['informado']:
                    e['informado_total'] += r['total']
                else:
                    e['todos_marcados'] = False
            else:
                especificos.append(r)

        if especificos:
            por_proyecto_acc.append({
                'proyecto_id': proyecto.id,
                'proyecto_nombre': proyecto.nombre,
                'renglones': especificos,
            })

    agrupados = []
    for clave, data in agrupables_acc.items():
        agrupados.append({
            'clave': clave,
            'etiqueta': data['etiqueta'],
            'unidad': data['unidad'],
            'grupo': data['grupo'],
            'total': round(data['total'], 4),
            'pendiente': round(data['pendiente'], 4),
            'informado_total': round(data['informado_total'], 4),
            'proyectos_count': data['proyectos_count'],
            'todos_marcados': data['todos_marcados'] and data['proyectos_count'] > 0,
        })
    agrupados.sort(key=lambda r: r['etiqueta'])
    por_proyecto_acc.sort(key=lambda b: b['proyecto_nombre'])

    return {
        'agrupados': agrupados,
        'por_proyecto': por_proyecto_acc,
    }


class ListaMaterialesGeneralView(APIView):
    """Aggregated materials list across all active projects of the user.

    PATCH propagates a check to every project that contributes to the row.
    The 'origen' field on each per-project MaterialInformado lets unmark
    only what the general view itself marked, preserving manual marks.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        proyectos = list(_proyectos_activos_for_user(request.user))
        return Response(_compute_lista_materiales_general(proyectos))

    def patch(self, request, clave=None):
        if not clave:
            return Response(
                {'detail': 'Falta la clave de material.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        informado = bool(request.data.get('informado'))
        proyectos = list(_proyectos_activos_for_user(request.user))

        # Only operate on projects that actually contribute to this clave —
        # otherwise we'd create stale MaterialInformado rows for projects
        # that don't even have the material.
        contributors = []
        for p in proyectos:
            if any(r['clave'] == clave for r in _compute_lista_materiales_proyecto(p)):
                contributors.append(p)

        with transaction.atomic():
            if informado:
                for p in contributors:
                    mi, _ = MaterialInformado.objects.get_or_create(
                        proyecto=p, clave_material=clave,
                    )
                    if not mi.informado:
                        mi.informado = True
                        mi.origen = MaterialOrigenCheck.GENERAL
                        mi.fecha_marcado = timezone.now()
                        mi.save()
            else:
                MaterialInformado.objects.filter(
                    proyecto__in=contributors,
                    clave_material=clave,
                    origen=MaterialOrigenCheck.GENERAL,
                ).update(informado=False, origen=None, fecha_marcado=None)

        return Response(_compute_lista_materiales_general(proyectos))


class GrupoBastidorViewSet(viewsets.ModelViewSet):
    """
    API endpoint para consultar, renombrar, mover modulos entre y reordenar
    los grupos de bastidor de un proyecto. Filtrar con ?proyecto=ID.

    Moden define los bastidores (orden de acopio y transporte). La ferralla
    dueña del proyecto puede ordenar bastidores, ordenar modulos dentro de
    su bastidor y dividir o unir un bastidor para repartirlo entre sus
    mesas; cambiar un modulo de bastidor sigue siendo solo de admin.

      - POST /grupos-bastidor/move-modulo/  -> {modulo_id, grupo_destino_id|null}
      - POST /grupos-bastidor/reorder/      -> {proyecto, orden: [grupo_id,...]}
      - POST /grupos-bastidor/{id}/dividir/ -> una parte por mesa inferior activa
      - POST /grupos-bastidor/{id}/unir/    -> recompone el bastidor raiz
      - DELETE /grupos-bastidor/{id}/       -> bastidor entero con sus modulos (admin)
    """
    queryset = _grupos_with_reorder_data(
        GrupoBastidor.objects.all()
    ).order_by('proyecto', 'indice')
    serializer_class = GrupoBastidorSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None
    http_method_names = ['get', 'patch', 'post', 'delete', 'head', 'options']

    def get_queryset(self):
        queryset = _grupos_with_reorder_data(
            GrupoBastidor.objects.all()
        ).order_by('proyecto', 'indice', 'sufijo', 'id')
        if not _is_admin(self.request.user):
            queryset = queryset.filter(proyecto__usuario=self.request.user, proyecto__fantasma=False)
        proyecto_id = self.request.query_params.get('proyecto', None)
        if proyecto_id is not None:
            queryset = queryset.filter(proyecto_id=proyecto_id)
        return queryset

    @staticmethod
    def _puede_gestionar(user, proyecto):
        return _is_admin(user) or _de_la_ferralla(user, proyecto)

    @staticmethod
    def _incidencia_para_cambiar(request, proyecto):
        """Lo que fija Moden (orden, mesa, division, espera) la ferralla solo
        lo cambia con la incidencia que conto al pulsar "Modificar
        bastidores". Devuelve (incidencia, respuesta 403); Moden no la necesita."""
        if _is_admin(request.user):
            return None, None
        incidencia = _incidencia_orden_abierta(request.user, request.data.get('incidencia'), proyecto=proyecto)
        if incidencia is None:
            return None, Response({'detail': BASTIDORES_SIN_INCIDENCIA}, status=status.HTTP_403_FORBIDDEN)
        return incidencia, None

    @staticmethod
    def _asignar_orden_raices(proyecto, orden_raices):
        """Numera los bastidores raiz 1..N en el orden dado; cada division
        hereda el indice de su raiz y se reletra B, C..."""
        grupos = list(proyecto.grupos_bastidor.order_by('indice', 'sufijo', 'id'))
        # Indices temporales para no chocar con la unique constraint.
        for g in grupos:
            GrupoBastidor.objects.filter(pk=g.pk).update(indice=10000 + g.pk)
        for i, raiz_id in enumerate(orden_raices, start=1):
            GrupoBastidor.objects.filter(pk=raiz_id).update(indice=i)
            divisiones = sorted(
                (g for g in grupos if g.dividido_de_id == raiz_id),
                key=lambda g: (g.sufijo, g.id),
            )
            for j, division in enumerate(divisiones):
                GrupoBastidor.objects.filter(pk=division.pk).update(
                    indice=i,
                    sufijo=chr(ord('B') + j),
                )

    @classmethod
    def _reindex_grupos(cls, proyecto):
        """Reasigna indices 1..N a los bastidores raiz manteniendo el orden actual."""
        raices = list(
            proyecto.grupos_bastidor.filter(dividido_de__isnull=True)
            .order_by('indice', 'id')
            .values_list('id', flat=True)
        )
        cls._asignar_orden_raices(proyecto, raices)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        proyecto_id = self.request.query_params.get('proyecto') if self.request else None
        if self.action == 'list' and proyecto_id and str(proyecto_id).isdigit():
            proyecto = Proyecto.objects.filter(pk=proyecto_id).first()
            if proyecto is not None and self._puede_gestionar(self.request.user, proyecto):
                context['prevision_bastidores'] = _prevision_bastidores(proyecto)
        return context

    @staticmethod
    def _grupos_respuesta(proyecto):
        grupos = _grupos_with_reorder_data(
            proyecto.grupos_bastidor.all()
        ).order_by('indice', 'sufijo', 'id')
        return GrupoBastidorSerializer(
            grupos, many=True, context={'prevision_bastidores': _prevision_bastidores(proyecto)},
        ).data

    @staticmethod
    def _replan_grupos_operativos(proyecto, user, moved_modulo_ids=()):
        """El plan persistido es la verdad: tras cambiarlo, rehacer las colas
        de todos los grupos de mesas donde el proyecto tenga trabajo.

        ``moved_modulo_ids``: modulos cambiados de bastidor a mano; conservan
        su imagen pero no fijan el bastidor de destino a la mesa donde estaban.
        """
        grupos_operativos_ids = list(
            GrupoMesas.objects.filter(
                Q(proyectos_cola__proyecto=proyecto)
                | Q(
                    mesas__queue_items__modulo__proyecto=proyecto,
                    mesas__queue_items__status__in=ACTIVE_QUEUE_STATUSES,
                )
            ).values_list('id', flat=True).distinct()
        )
        grupos_operativos = list(
            GrupoMesas.objects.select_for_update()
            .filter(id__in=grupos_operativos_ids)
            .order_by('id')
        )
        planner = GrupoMesasViewSet()
        for grupo_operativo in grupos_operativos:
            planner._replan_after_plan_change(
                grupo_operativo,
                user,
                proyecto=proyecto,
                ignore_pin_modulo_ids=moved_modulo_ids,
            )

    @staticmethod
    def _grupo_mesas_para_bastidor(grupo):
        """Grupo de mesas donde se fabrica (o se va a fabricar) este bastidor."""
        if grupo.asignado_a_id and grupo.asignado_a.activa:
            return grupo.asignado_a
        return (
            GrupoMesas.objects.filter(
                Q(proyectos_cola__proyecto=grupo.proyecto)
                | Q(
                    mesas__queue_items__modulo__proyecto=grupo.proyecto,
                    mesas__queue_items__status__in=ACTIVE_QUEUE_STATUSES,
                ),
                activa=True,
            ).order_by('id').first()
        )

    @staticmethod
    def _reindex_modulos_intra(grupo):
        """Reasigna orden_intra 1..N a los modulos del grupo respetando su
        orden actual (orden_intra existente; fallback a nombre natural).

        Lee de la BD y no de ``grupo.modulos`` porque el objeto puede traer
        los modulos prefetched de antes de moverlos."""
        modulos = sorted(
            Modulo.objects.filter(grupo_bastidor=grupo),
            key=lambda m: (m.orden_intra or 0, _natural_sort_key(m.nombre)),
        )
        for i, m in enumerate(modulos, start=1):
            if m.orden_intra != i:
                m.orden_intra = i
                m.save(update_fields=['orden_intra'])

    @staticmethod
    def _modulo_es_movible(modulo, *, cross_group):
        """Apply the same production-aware rule exposed by the serializers."""
        # cross_group queda en la firma por compatibilidad con la llamada,
        # pero ya no condiciona la decision.
        del cross_group  # noqa: usado solo para documentar el contrato.
        return module_reorderability(modulo)

    @action(detail=True, methods=['post'], url_path='dividir')
    @transaction.atomic
    def dividir(self, request, pk=None):
        """Reparte el bastidor entre todas las mesas inferiores activas.

        Las partes (2B, 2C...) solo existen para fabricar: en el acopio y el
        transporte siguen siendo el bastidor 2. Lo que ya se esta mostrando
        se queda en la raiz; el resto de pendientes se alterna en orden de
        fabricacion. Un bastidor dividido no se vuelve a dividir: se une.
        """
        grupo = self.get_object()
        proyecto = grupo.proyecto
        if not self._puede_gestionar(request.user, proyecto):
            return Response({'detail': 'No puedes gestionar bastidores de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        incidencia, sin_incidencia = self._incidencia_para_cambiar(request, proyecto)
        if sin_incidencia:
            return sin_incidencia
        if grupo.dividido_de_id is not None or grupo.divisiones.exists():
            return Response(
                {'detail': 'Este bastidor ya esta dividido. Unelo antes de volver a dividirlo.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        grupo_mesas = self._grupo_mesas_para_bastidor(grupo)
        if grupo_mesas is None:
            return Response(
                {'detail': 'Planifica el proyecto en un grupo de mesas antes de dividir.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        partes = grupo_mesas.mesas.filter(tipo=MesaTipo.INFERIOR, activa=True).count()
        if partes < 2:
            return Response(
                {'detail': 'Solo hay una mesa de inferior activa: no hay entre que dividir.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        modulos = sorted(
            Modulo.objects.filter(grupo_bastidor=grupo),
            key=lambda m: (m.orden_intra or 0, _natural_sort_key(m.nombre)),
        )
        mostrando_ids = set(
            MesaQueueItem.objects.filter(
                modulo__in=modulos,
                fase='INFERIOR',
                status=MesaQueueStatus.MOSTRANDO,
            ).values_list('modulo_id', flat=True)
        )
        pendientes = [
            m for m in modulos
            if not m.inferior_hecho and not m.cerrado and m.id not in mostrando_ids
        ]
        if len(pendientes) < 2:
            return Response(
                {'detail': 'No hay modulos pendientes suficientes para repartir.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        partes = min(partes, len(pendientes))
        base, resto = divmod(len(pendientes), partes)
        movidos = self._repartir_en_partes(
            grupo, pendientes, [base + (1 if j < resto else 0) for j in range(partes)],
        )

        # Los modulos que pasan a una parte no la atan a la mesa de la raiz:
        # cada parte busca una mesa distinta.
        self._replan_grupos_operativos(proyecto, request.user, moved_modulo_ids=movidos)
        if incidencia is not None:
            _sumar_cambio_orden(incidencia)
        return Response(self._grupos_respuesta(proyecto))

    @staticmethod
    def _modulos_por_parte(pendientes, cuotas):
        """Que pendientes van a cada parte (``cuotas[j]`` modulos cada una).

        La cola inferior fabrica el bastidor de abajo arriba: se alterna en
        ese orden para que cada parte empiece por lo que tocaba antes.
        """
        quedan = list(cuotas)
        partes = [[] for _ in cuotas]
        parte = 0
        for m in reversed(pendientes):
            while quedan[parte] == 0:
                parte = (parte + 1) % len(quedan)
            quedan[parte] -= 1
            partes[parte].append(m)
            parte = (parte + 1) % len(quedan)
        return partes

    @classmethod
    def _repartir_en_partes(cls, grupo, pendientes, cuotas):
        """Reparte los pendientes del bastidor en partes (la raiz y 2B, 2C...)
        de ``cuotas[j]`` modulos cada una (``_modulos_por_parte``) y devuelve
        los ids que cambian de parte.
        """
        # Guardar el orden original de todo el bastidor para poder unirlo despues.
        for m in Modulo.objects.filter(grupo_bastidor=grupo):
            m.orden_intra_previo = m.orden_intra or 0
            m.save(update_fields=['orden_intra_previo'])

        divisiones = [
            GrupoBastidor.objects.create(
                proyecto=grupo.proyecto,
                indice=grupo.indice,
                sufijo=chr(ord('B') + j),
                dividido_de=grupo,
                asignado_a=grupo.asignado_a,
                en_espera=grupo.en_espera,
            )
            for j in range(len(cuotas) - 1)
        ]
        movidos = []
        for parte, modulos in enumerate(cls._modulos_por_parte(pendientes, cuotas)):
            if not parte:
                continue
            for m in modulos:
                m.grupo_bastidor = divisiones[parte - 1]
                m.save(update_fields=['grupo_bastidor'])
                movidos.append(m.id)
        for g in (grupo, *divisiones):
            cls._reindex_modulos_intra(g)
        return movidos

    @action(detail=True, methods=['post'], url_path='espera')
    @transaction.atomic
    def espera(self, request, pk=None):
        """Aparta el bastidor de las mesas ({en_espera: true}) o lo suelta.

        Moden lo marca al subirlo cuando el cliente no tiene el acero
        cortado; la ferralla lo suelta cuando lo tiene, o lo aparta ella
        misma. Un bastidor dividido se aparta y se suelta con sus partes.
        """
        grupo = self.get_object()
        proyecto = grupo.proyecto
        if not self._puede_gestionar(request.user, proyecto):
            return Response({'detail': 'No puedes gestionar bastidores de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        valor = request.data.get('en_espera')
        if not isinstance(valor, bool):
            return Response({'detail': 'Envia {en_espera: true|false}.'},
                            status=status.HTTP_400_BAD_REQUEST)
        # Apartarlo cambia el plan de Moden; soltarlo (p.ej. el que Moden
        # aparto al subirlo sin acero) es lo normal y no pide nada.
        incidencia = None
        if valor:
            incidencia, sin_incidencia = self._incidencia_para_cambiar(request, proyecto)
            if sin_incidencia:
                return sin_incidencia
        raiz = grupo.raiz
        familia = list(GrupoBastidor.objects.filter(Q(pk=raiz.pk) | Q(dividido_de=raiz)))
        if valor:
            # Al apartarlo pierde sus items: recordar la mesa en la que
            # estaba para que siga en su columna y vuelva a ella al soltarlo.
            for g in familia:
                if g.mesa_preferida_id is None:
                    item = (
                        MesaQueueItem.objects.select_related('mesa')
                        .filter(
                            modulo__grupo_bastidor=g,
                            fase='INFERIOR',
                            status__in=ACTIVE_QUEUE_STATUSES,
                            mesa__activa=True,
                            mesa__tipo=MesaTipo.INFERIOR,
                        )
                        .order_by('position', 'id')
                        .first()
                    )
                    if item is not None:
                        g.mesa_preferida = item.mesa
                        g.save(update_fields=['mesa_preferida'])
        GrupoBastidor.objects.filter(id__in=[g.id for g in familia]).update(en_espera=valor)
        self._replan_grupos_operativos(proyecto, request.user)
        if incidencia is not None:
            _sumar_cambio_orden(incidencia)
        return Response(self._grupos_respuesta(proyecto))

    @action(detail=True, methods=['post'], url_path='mesa')
    @transaction.atomic
    def mesa(self, request, pk=None):
        """Lleva el bastidor a una mesa inferior ({mesa: id}) o lo suelta ({mesa: null}).

        El bastidor queda fijado a esa mesa hasta que lo muevan otra vez o la
        mesa deje de ser una inferior activa. Los bastidores sin fijar los
        sigue repartiendo el planificador.
        """
        grupo = self.get_object()
        proyecto = grupo.proyecto
        if not self._puede_gestionar(request.user, proyecto):
            return Response({'detail': 'No puedes gestionar bastidores de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        incidencia, sin_incidencia = self._incidencia_para_cambiar(request, proyecto)
        if sin_incidencia:
            return sin_incidencia

        mesa_id = request.data.get('mesa')
        if mesa_id in (None, '', 'null'):
            grupo.mesa_preferida = None
        else:
            try:
                mesa = Mesa.objects.select_related('grupo').get(pk=int(mesa_id))
            except (TypeError, ValueError, Mesa.DoesNotExist):
                return Response({'detail': 'Mesa no encontrada.'}, status=status.HTTP_404_NOT_FOUND)
            if mesa.usuario_id != proyecto.usuario_id:
                return Response({'detail': 'Esa mesa no es de la ferralla del proyecto.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if mesa.tipo != MesaTipo.INFERIOR or not mesa.activa:
                return Response({'detail': 'Solo se puede llevar un bastidor a una mesa inferior activa.'},
                                status=status.HTTP_400_BAD_REQUEST)
            grupo.mesa_preferida = mesa
        grupo.save(update_fields=['mesa_preferida'])

        self._replan_grupos_operativos(proyecto, request.user)
        if incidencia is not None:
            _sumar_cambio_orden(incidencia)
        return Response(self._grupos_respuesta(proyecto))

    @action(detail=True, methods=['post'], url_path='unir')
    @transaction.atomic
    def unir(self, request, pk=None):
        """Devuelve las partes al bastidor raiz recomponiendo el orden original."""
        grupo = self.get_object()
        proyecto = grupo.proyecto
        if not self._puede_gestionar(request.user, proyecto):
            return Response({'detail': 'No puedes gestionar bastidores de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        raiz = grupo.raiz
        divisiones = list(raiz.divisiones.all())
        if not divisiones:
            return Response({'detail': 'Este bastidor no esta dividido.'},
                            status=status.HTTP_400_BAD_REQUEST)

        devueltos = list(
            Modulo.objects.filter(grupo_bastidor__in=divisiones).values_list('id', flat=True)
        )
        Modulo.objects.filter(id__in=devueltos).update(grupo_bastidor=raiz)
        modulos = sorted(
            Modulo.objects.filter(grupo_bastidor=raiz),
            key=lambda m: (
                m.orden_intra_previo is None,
                m.orden_intra_previo or 0,
                m.orden_intra or 0,
                _natural_sort_key(m.nombre),
            ),
        )
        for i, m in enumerate(modulos, start=1):
            m.orden_intra = i
            m.orden_intra_previo = None
            m.save(update_fields=['orden_intra', 'orden_intra_previo'])
        for division in divisiones:
            division.delete()
        # Unido a mano: el planificador ya no lo vuelve a dividir solo.
        if not raiz.sin_division_automatica:
            raiz.sin_division_automatica = True
            raiz.save(update_fields=['sin_division_automatica'])

        self._replan_grupos_operativos(proyecto, request.user, moved_modulo_ids=devueltos)
        return Response(self._grupos_respuesta(proyecto))

    @action(detail=False, methods=['post'], url_path='move-modulo')
    @transaction.atomic
    def move_modulo(self, request):
        modulo_id = request.data.get('modulo_id')
        grupo_destino_id = request.data.get('grupo_destino_id')  # null => crear nuevo
        index_destino = request.data.get('index_destino')  # 0-based; None => append

        if not modulo_id:
            return Response({'detail': 'modulo_id es obligatorio.'},
                            status=status.HTTP_400_BAD_REQUEST)

        if index_destino is not None:
            try:
                index_destino = int(index_destino)
            except (TypeError, ValueError):
                return Response({'detail': 'index_destino debe ser un entero o null.'},
                                status=status.HTTP_400_BAD_REQUEST)

        try:
            modulo = Modulo.objects.select_related('proyecto', 'grupo_bastidor').get(pk=modulo_id)
        except Modulo.DoesNotExist:
            return Response({'detail': 'Modulo no encontrado.'},
                            status=status.HTTP_404_NOT_FOUND)

        proyecto = modulo.proyecto
        grupo_origen = modulo.grupo_bastidor

        # cross_group: cambia de bastidor (incluye crear uno nuevo).
        cross_group = (
            grupo_destino_id in [None, '', 'null']
            or (grupo_origen and str(grupo_destino_id) != str(grupo_origen.id))
            or grupo_origen is None
        )
        # La ferralla ordena dentro de su bastidor; cambiar de bastidor
        # altera el acopio y el transporte, asi que sigue siendo de admin.
        if not _is_admin(request.user):
            if cross_group or not _de_la_ferralla(request.user, proyecto):
                return Response({'detail': 'Solo admin puede mover modulos entre bastidores.'},
                                status=status.HTTP_403_FORBIDDEN)
        movible, error = self._modulo_es_movible(modulo, cross_group=cross_group)
        if not movible:
            return Response({'detail': error}, status=status.HTTP_409_CONFLICT)

        # Resolver grupo destino (o crear uno nuevo).
        if grupo_destino_id in [None, '', 'null']:
            ultimo = proyecto.grupos_bastidor.order_by('-indice').first()
            siguiente_indice = (ultimo.indice + 1) if ultimo else 1
            grupo_destino = GrupoBastidor.objects.create(
                proyecto=proyecto,
                indice=siguiente_indice,
                nombre=f'Bastidor {siguiente_indice}',
            )
            grupo_destino_creado = True
        else:
            try:
                grupo_destino = proyecto.grupos_bastidor.get(pk=grupo_destino_id)
            except GrupoBastidor.DoesNotExist:
                return Response({'detail': 'Bastidor destino no encontrado en este proyecto.'},
                                status=status.HTTP_404_NOT_FOUND)
            grupo_destino_creado = False

        same_group = grupo_origen and grupo_origen.id == grupo_destino.id

        # Inserta `modulo` en la lista del grupo destino en la posicion
        # index_destino (0-based) y reindexa orden_intra 1..N.
        # Si same_group: remueve primero del orden actual y reinserta.
        destino_modulos = sorted(
            _modules_with_reorder_data(grupo_destino.modulos.all()),
            key=lambda m: (m.orden_intra or 0, _natural_sort_key(m.nombre)),
        )
        if same_group:
            destino_modulos = [m for m in destino_modulos if m.id != modulo.id]

        if index_destino is None or index_destino < 0:
            insert_at = len(destino_modulos)
        else:
            insert_at = min(index_destino, len(destino_modulos))

        # INF fabrica el bastidor en orden inverso al card: los modulos de
        # abajo salen primero. Un modulo nuevo no puede colocarse debajo de
        # trabajo ya iniciado o terminado porque se adelantaría a ese trabajo.
        # Clampamos al primer hueco seguro por encima del primer bloqueado.
        first_locked = None
        for i, m in enumerate(destino_modulos):
            movible_destino, _ = module_reorderability(m)
            if not movible_destino:
                first_locked = i
                break
        if first_locked is not None and insert_at > first_locked:
            insert_at = first_locked

        destino_modulos.insert(insert_at, modulo)

        # Persistir cambio de grupo si aplica.
        if not same_group:
            modulo.grupo_bastidor = grupo_destino
            modulo.save(update_fields=['grupo_bastidor'])

        # Reasignar orden_intra 1..N en destino.
        for i, m in enumerate(destino_modulos, start=1):
            if m.orden_intra != i:
                m.orden_intra = i
                m.save(update_fields=['orden_intra'])

        # Limpiar y reindexar origen si cambio de grupo. Una raiz dividida
        # se conserva aunque quede vacia: sus partes siguen colgando de ella.
        if not same_group and grupo_origen:
            if not grupo_origen.modulos.exists() and not grupo_origen.divisiones.exists():
                grupo_origen.delete()
            else:
                self._reindex_modulos_intra(grupo_origen)

        # Reindexar indices de grupos 1..N (puede haber borrado el origen).
        self._reindex_grupos(proyecto)

        # El grupo del modulo y su cola operativa son una sola decision: las
        # colas se rehacen desde el plan, conservando la imagen en curso.
        self._replan_grupos_operativos(
            proyecto, request.user,
            moved_modulo_ids=() if same_group else (modulo.id,),
        )
        return Response(self._grupos_respuesta(proyecto))

    @action(detail=False, methods=['post'], url_path='reorder')
    def reorder(self, request):
        proyecto_id = request.data.get('proyecto')
        orden = request.data.get('orden')

        if not proyecto_id or not isinstance(orden, list):
            return Response(
                {'detail': 'Envia {proyecto, orden:[grupo_id,...]}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            proyecto = Proyecto.objects.get(pk=proyecto_id)
        except Proyecto.DoesNotExist:
            return Response({'detail': 'Proyecto no encontrado.'},
                            status=status.HTTP_404_NOT_FOUND)
        if not self._puede_gestionar(request.user, proyecto):
            return Response({'detail': 'No puedes reordenar bastidores de otra ferralla.'},
                            status=status.HTTP_403_FORBIDDEN)
        incidencia, sin_incidencia = self._incidencia_para_cambiar(request, proyecto)
        if sin_incidencia:
            return sin_incidencia

        # Se acepta el orden de todos los grupos o solo el de las raices:
        # las divisiones siempre van pegadas a su raiz.
        grupos_proyecto = list(proyecto.grupos_bastidor.all())
        ids_proyecto = {g.id for g in grupos_proyecto}
        ids_raiz = {g.id for g in grupos_proyecto if g.dividido_de_id is None}
        try:
            ids_orden = [int(x) for x in orden]
        except (TypeError, ValueError):
            return Response({'detail': 'orden debe ser una lista de ids.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if set(ids_orden) not in (ids_proyecto, ids_raiz) or len(set(ids_orden)) != len(ids_orden):
            return Response(
                {'detail': 'El nuevo orden debe contener exactamente los mismos bastidores del proyecto.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        orden_raices = [gid for gid in ids_orden if gid in ids_raiz]

        with transaction.atomic():
            self._asignar_orden_raices(proyecto, orden_raices)
            # El orden de los cards es tambien el orden de fabricacion.
            self._replan_grupos_operativos(proyecto, request.user)
            if incidencia is not None:
                _sumar_cambio_orden(incidencia)

        return Response(self._grupos_respuesta(proyecto))

    def destroy(self, request, *args, **kwargs):
        """Borra el bastidor entero (con sus partes de fabricacion) y todos
        sus modulos. Solo admin y solo si nada se ha fabricado; fotos,
        historial de cola o un modulo avanzado en mesa piden ?force=true,
        como al borrar un modulo."""
        if not _is_admin(request.user):
            return Response(
                {'detail': 'Solo admin puede eliminar bastidores.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        raiz = self.get_object().raiz
        proyecto = raiz.proyecto
        force = str(request.query_params.get('force', '')).lower() in (
            'true', '1', 'yes'
        )
        modulos = list(Modulo.objects.filter(
            Q(grupo_bastidor=raiz) | Q(grupo_bastidor__dividido_de=raiz)
        ))
        con_fabricacion = [m.nombre for m in modulos if _modulo_con_fabricacion(m)]
        if con_fabricacion:
            return Response(
                {
                    'detail': (
                        'No se puede eliminar: ya tienen fabricacion, fases '
                        f'terminadas o estan cerrados: {", ".join(con_fabricacion)}.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )
        items = MesaQueueItem.objects.filter(modulo__in=modulos)
        necesita_force = (
            FotoFabricacion.objects.filter(modulo__in=modulos).exists()
            or items.filter(status=MesaQueueStatus.HECHO).exists()
            or items.filter(
                status=MesaQueueStatus.MOSTRANDO,
                mesa__current_image_index__gt=EARLY_IMAGE_INDEX_LIMIT,
            ).exists()
        )
        if necesita_force and not force:
            return Response(
                {
                    'detail': (
                        'El bastidor tiene fotos, historial de cola o un modulo '
                        'avanzado en mesa. Reintenta con ?force=true para '
                        'confirmar el borrado.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        # Sin renumerar, como al borrar sus modulos uno a uno: cada bastidor
        # guarda su nombre ('Bastidor 4') y el siguiente que se cree toma el
        # ultimo indice + 1, asi que renumerar repetiria nombres.
        with transaction.atomic():
            _borrar_modulos(modulos)
            GrupoBastidor.objects.filter(pk=raiz.pk).delete()

        return Response(self._grupos_respuesta(proyecto))

    @action(detail=False, methods=['post'], url_path='eliminar-todos')
    def eliminar_todos(self, request):
        """Borra de una vez todos los bastidores que se podrian borrar uno a
        uno (con sus partes y sus modulos); los que ya tienen fabricacion se
        quedan. Solo admin; como al borrar uno, fotos, historial de cola o un
        modulo avanzado en mesa piden ?force=true."""
        if not _is_admin(request.user):
            return Response(
                {'detail': 'Solo admin puede eliminar bastidores.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        proyecto_id = str(request.data.get('proyecto') or '')
        proyecto = Proyecto.objects.filter(pk=proyecto_id).first() if proyecto_id.isdigit() else None
        if proyecto is None:
            return Response({'detail': 'Proyecto no encontrado.'}, status=status.HTTP_404_NOT_FOUND)
        force = str(request.query_params.get('force', '')).lower() in ('true', '1', 'yes')

        modulos_de = {}
        for modulo in Modulo.objects.filter(proyecto=proyecto, grupo_bastidor__isnull=False).select_related('grupo_bastidor'):
            raiz_id = modulo.grupo_bastidor.dividido_de_id or modulo.grupo_bastidor_id
            modulos_de.setdefault(raiz_id, []).append(modulo)
        borrables = [
            raiz.pk for raiz in proyecto.grupos_bastidor.filter(dividido_de__isnull=True)
            if not any(_modulo_con_fabricacion(m) for m in modulos_de.get(raiz.pk, []))
        ]
        if not borrables:
            return Response(
                {'detail': 'No hay bastidores que se puedan eliminar: todos tienen fabricacion.'},
                status=status.HTTP_409_CONFLICT,
            )
        modulos = [m for pk in borrables for m in modulos_de.get(pk, [])]
        items = MesaQueueItem.objects.filter(modulo__in=modulos)
        necesita_force = (
            FotoFabricacion.objects.filter(modulo__in=modulos).exists()
            or items.filter(status=MesaQueueStatus.HECHO).exists()
            or items.filter(
                status=MesaQueueStatus.MOSTRANDO,
                mesa__current_image_index__gt=EARLY_IMAGE_INDEX_LIMIT,
            ).exists()
        )
        if necesita_force and not force:
            return Response(
                {
                    'detail': (
                        'Hay bastidores con fotos, historial de cola o un modulo '
                        'avanzado en mesa. Reintenta con ?force=true para '
                        'confirmar el borrado.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        with transaction.atomic():
            _borrar_modulos(modulos)
            GrupoBastidor.objects.filter(pk__in=borrables).delete()

        return Response(self._grupos_respuesta(proyecto))


def _modulo_con_fabricacion(modulo):
    return (
        modulo.estado != ModuloEstado.PENDIENTE
        or modulo.inferior_hecho
        or modulo.superior_hecho
        or modulo.cerrado
    )


def _borrar_modulos(modulos):
    """Borra modulos ya validados: sus imagenes y fotos del disco (al
    confirmar), sus filas de cola compactando las mesas afectadas y el
    bastidor que se quede vacio."""
    modulo_ids = [modulo.id for modulo in modulos]
    items = MesaQueueItem.objects.filter(modulo_id__in=modulo_ids)
    affected_mesa_ids = list(items.values_list('mesa_id', flat=True).distinct())
    showing_mesa_ids = set(
        items.filter(status=MesaQueueStatus.MOSTRANDO)
        .values_list('mesa_id', flat=True)
    )
    media_snapshots = [collect_module_media(modulo) for modulo in modulos]
    bastidor_ids = {m.grupo_bastidor_id for m in modulos if m.grupo_bastidor_id}

    with transaction.atomic():
        for modulo in modulos:
            modulo.delete()

        # Partes antes que raices: una raiz dividida se conserva mientras
        # tenga partes, aunque se quede sin modulos propios.
        bastidores = sorted(
            GrupoBastidor.objects.filter(id__in=bastidor_ids),
            key=lambda bastidor: bastidor.dividido_de_id is None,
        )
        for bastidor in bastidores:
            remaining_modules = list(bastidor.modulos.order_by('orden_intra', 'id'))
            if not remaining_modules:
                if not bastidor.divisiones.exists():
                    bastidor.delete()
                continue
            for index, remaining in enumerate(remaining_modules, start=1):
                if remaining.orden_intra != index:
                    remaining.orden_intra = index
                    remaining.save(update_fields=['orden_intra'])

        for mesa in Mesa.objects.select_for_update().filter(
            id__in=affected_mesa_ids
        ):
            active_items = list(
                mesa.queue_items.filter(status__in=ACTIVE_QUEUE_STATUSES)
                .order_by('position', 'id')
            )
            current = next(
                (
                    item for item in active_items
                    if item.status == MesaQueueStatus.MOSTRANDO
                ),
                None,
            )
            if current is None and active_items:
                current = active_items[0]

            for position, item in enumerate(active_items):
                desired_status = (
                    MesaQueueStatus.MOSTRANDO
                    if current and item.id == current.id
                    else MesaQueueStatus.EN_COLA
                )
                updates = []
                if item.position != position:
                    item.position = position
                    updates.append('position')
                if item.status != desired_status:
                    item.status = desired_status
                    updates.append('status')
                if updates:
                    item.save(update_fields=updates)

            if mesa.id in showing_mesa_ids:
                mesa.imagen_actual = current.imagen if current else None
                mesa.current_image_index = 0
                mesa.save(update_fields=[
                    'imagen_actual',
                    'current_image_index',
                    'ultima_actualizacion',
                ])

        for snapshot in media_snapshots:
            transaction.on_commit(
                lambda snapshot=snapshot: delete_module_media(snapshot),
                robust=True,
            )


class ModuloViewSet(viewsets.ModelViewSet):
    """
    API endpoint que permite ver, crear, editar y borrar módulos.
    """
    queryset = Modulo.objects.prefetch_related('detalles_fase').all().order_by("id")
    serializer_class = ModuloSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.action in ('completar', 'completar_fase', 'cerrar', 'reiniciar',
                           'create', 'update', 'partial_update', 'destroy'):
            return [permissions.IsAdminUser()]
        return super().get_permissions()

    def get_queryset(self):
        from django.db.models import Count
        queryset = _modules_with_reorder_data(
            Modulo.objects.prefetch_related('detalles_fase').all().annotate(
                _fotos_count=Count('fotos_fabricacion')
            )
        ).order_by("id")
        if not _is_admin(self.request.user):
            queryset = queryset.filter(proyecto__usuario=self.request.user, proyecto__fantasma=False)
        proyecto_id = self.request.query_params.get('proyecto', None)
        if proyecto_id is not None:
            queryset = queryset.filter(proyecto_id=proyecto_id)
        return queryset

    def destroy(self, request, *args, **kwargs):
        if not _is_admin(request.user):
            return Response(
                {'detail': 'Solo admin puede eliminar modulos.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        modulo = self.get_object()
        force = str(request.query_params.get('force', '')).lower() in (
            'true', '1', 'yes'
        )
        has_done_queue = modulo.mesa_queue_items.filter(
            status=MesaQueueStatus.HECHO
        ).exists()
        if _modulo_con_fabricacion(modulo):
            return Response(
                {
                    'detail': (
                        'No se puede eliminar: el modulo ya tiene fabricacion, '
                        'fases terminadas o esta cerrado.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        has_photos = modulo.fotos_fabricacion.exists()
        if (has_photos or has_done_queue) and not force:
            return Response(
                {
                    'detail': (
                        'El modulo pendiente tiene fotos o historial de cola. '
                        'Reintenta con ?force=true para confirmar el borrado.'
                    ),
                    'fotos': has_photos,
                    'cola_finalizada': has_done_queue,
                },
                status=status.HTTP_409_CONFLICT,
            )

        showing_items = list(
            modulo.mesa_queue_items.select_related('mesa').filter(
                status=MesaQueueStatus.MOSTRANDO
            )
        )
        advanced_mesas = [
            item.mesa.nombre
            for item in showing_items
            if item.mesa.current_image_index > EARLY_IMAGE_INDEX_LIMIT
        ]
        if advanced_mesas and not force:
            return Response(
                {
                    'detail': (
                        'No se puede eliminar mientras se fabrica en: '
                        f'{", ".join(advanced_mesas)}.'
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        _borrar_modulos([modulo])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @staticmethod
    def _reiniciar_fases(modulo, fases, user=None):
        queue_items = MesaQueueItem.objects.filter(
            modulo=modulo,
            fase__in=fases,
        )
        assignment_hints = capture_phase_assignment_hints(modulo, fases)
        affected_mesa_ids = list(
            queue_items.values_list('mesa_id', flat=True).distinct()
        )

        if Fase.INFERIOR in fases:
            modulo.inferior_hecho = False
            modulo.superior_needed_at = None
        if Fase.SUPERIOR in fases:
            modulo.superior_hecho = False
            # A manual SUP reset means the component is physically waiting
            # for rework, regardless of the persisted INF phase state.
            modulo.superior_needed_at = timezone.now()

        repeated_name = _module_repeat_name(modulo.nombre)
        name_changed = repeated_name != modulo.nombre
        modulo.nombre = repeated_name
        modulo.cerrado = False
        modulo.cerrado_at = None
        modulo.cerrado_by = None
        modulo.estado = (
            ModuloEstado.EN_PROGRESO
            if modulo.inferior_hecho or modulo.superior_hecho
            else ModuloEstado.PENDIENTE
        )
        modulo.completado_at = None
        update_fields = [
            'inferior_hecho',
            'superior_hecho',
            'cerrado',
            'cerrado_at',
            'cerrado_by',
            'estado',
            'completado_at',
            'superior_needed_at',
        ]
        if name_changed:
            update_fields.append('nombre')
        modulo.save(update_fields=update_fields)

        queue_items.delete()
        sync_module_phases(
            modulo,
            fases,
            assigned_by=user,
            hints=assignment_hints,
            prioritize=True,
        )

        for mesa in Mesa.objects.filter(id__in=affected_mesa_ids):
            current_item = (
                mesa.queue_items.filter(status=MesaQueueStatus.MOSTRANDO)
                .order_by('position')
                .first()
            )
            current_image = current_item.imagen if current_item else None
            current_image_id = current_image.id if current_image else None
            if mesa.imagen_actual_id == current_image_id:
                continue

            mesa.imagen_actual = current_image
            mesa.current_image_index = 0
            mesa.save(update_fields=[
                'imagen_actual',
                'current_image_index',
                'ultima_actualizacion',
            ])

    @staticmethod
    def _completar_fases(modulo, fases, user):
        if Fase.INFERIOR in fases:
            modulo.inferior_hecho = True
            if (
                Fase.SUPERIOR not in fases
                and not modulo.superior_hecho
                and modulo.superior_needed_at is None
            ):
                modulo.superior_needed_at = timezone.now()
        if Fase.SUPERIOR in fases:
            modulo.superior_hecho = True
            modulo.superior_needed_at = None
        modulo.actualizar_estado()

        now = timezone.now()
        pending_items = (
            MesaQueueItem.objects.filter(modulo=modulo, fase__in=fases)
            .exclude(status=MesaQueueStatus.HECHO)
        )
        affected_group_ids = set(
            pending_items.exclude(mesa__grupo_id=None)
            .values_list('mesa__grupo_id', flat=True)
        )
        for item in pending_items:
            item.status = MesaQueueStatus.HECHO
            if item.done_at is None:
                item.done_at = now
            item.done_by = user
            item.save(update_fields=['status', 'done_at', 'done_by'])
            close_showing_interval(item, EventoFabricacionTipo.FIN)

        for group in GrupoMesas.objects.filter(id__in=affected_group_ids):
            reconcile_superior_queue_if_adaptive(group)

    @action(detail=True, methods=['get'])
    def imagenes(self, request, pk=None):
        """Get all images for a module."""
        modulo = self.get_object()
        imagenes = modulo.imagenes.filter(activo=True).order_by('fase', 'orden')
        serializer = ImagenSerializer(imagenes, many=True, context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def cerrar(self, request, pk=None):
        """Close a module (supervisor action)."""
        from django.utils import timezone
        modulo = self.get_object()
        if not (modulo.inferior_hecho and modulo.superior_hecho):
            return Response(
                {'detail': 'No se puede cerrar: faltan fases por completar'},
                status=status.HTTP_400_BAD_REQUEST
            )
        modulo.cerrado = True
        modulo.cerrado_at = timezone.now()
        modulo.cerrado_by = request.user
        modulo.actualizar_estado()
        serializer = self.get_serializer(modulo)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def completar(self, request, pk=None):
        """Force module to COMPLETADO (both phases marked done).
        Also marks any linked MesaQueueItems as HECHO so the module
        disappears from mesa queues and shows up in production stats.
        """
        user = request.user if request.user.is_authenticated else None
        with transaction.atomic():
            modulo = self.get_object()
            self._completar_fases(
                modulo,
                {Fase.INFERIOR, Fase.SUPERIOR},
                user,
            )

        serializer = self.get_serializer(modulo)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='completar-fase')
    def completar_fase(self, request, pk=None):
        """Complete one phase while preserving the state of the other."""
        input_serializer = FaseModuloSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        fase = input_serializer.validated_data['fase']
        user = request.user if request.user.is_authenticated else None

        with transaction.atomic():
            modulo = self.get_object()
            self._completar_fases(modulo, {fase}, user)

        serializer = self.get_serializer(modulo)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def reiniciar(self, request, pk=None):
        """Reset module to PENDIENTE and clear stale mesa assignments.

        Replanning creates fresh MesaQueueItem rows. Deleting instead of
        reactivating historical HECHO rows avoids duplicate active assignments
        when a module was completed/replanned more than once.
        """
        with transaction.atomic():
            modulo = self.get_object()
            self._reiniciar_fases(
                modulo,
                {Fase.INFERIOR, Fase.SUPERIOR},
                request.user,
            )

        serializer = self.get_serializer(modulo)
        return Response(serializer.data)

    @action(detail=True, methods=['post'], url_path='reiniciar-fase')
    def reiniciar_fase(self, request, pk=None):
        """Reset one phase while preserving the other phase and its queue."""
        input_serializer = FaseModuloSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        fase = input_serializer.validated_data['fase']

        with transaction.atomic():
            modulo = self.get_object()
            self._reiniciar_fases(modulo, {fase}, request.user)

        serializer = self.get_serializer(modulo)
        return Response(serializer.data)

    def perform_create(self, serializer):
        modulo = serializer.save()
        _assign_modulo_to_group_on_create(modulo)
        sync_new_module(modulo, assigned_by=self.request.user)


class ImagenViewSet(viewsets.ModelViewSet):
    """
    API endpoint para gestionar imágenes.
    """
    queryset = Imagen.objects.select_related('modulo').all().order_by("id")
    serializer_class = ImagenSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        queryset = Imagen.objects.select_related('modulo').filter(activo=True).order_by("modulo", "fase", "orden")
        if not _is_admin(self.request.user):
            queryset = queryset.filter(modulo__proyecto__usuario=self.request.user, modulo__proyecto__fantasma=False)
        modulo_id = self.request.query_params.get('modulo', None)
        fase = self.request.query_params.get('fase', None)
        if modulo_id is not None:
            queryset = queryset.filter(modulo_id=modulo_id)
        if fase is not None:
            queryset = queryset.filter(fase=fase)
        return queryset


def _promote_next_if_idle(mesa):
    """If the mesa shows nothing but has EN_COLA work, show the first item.

    Same transition as MesaQueueItemViewSet.mostrar and DeviceViewSet.mark_done,
    taken under the mesa row lock so the dashboard poll, the player poll and
    a supervisor click cannot promote two different items. Returns the
    promoted item or None.
    """
    from api.models import MesaQueueStatus

    with transaction.atomic():
        locked = Mesa.objects.select_for_update().get(pk=mesa.pk)
        if locked.queue_items.filter(status=MesaQueueStatus.MOSTRANDO).exists():
            return None
        next_item = siguiente_activable(locked, (
            locked.queue_items.select_for_update()
            .filter(status=MesaQueueStatus.EN_COLA).order_by('position', 'id')
        ))
        if next_item is None:
            return None
        activate_queue_item(locked, next_item)
        # Keep the caller's instance in sync without another query.
        mesa.imagen_actual = locked.imagen_actual
        mesa.current_image_index = locked.current_image_index
        return next_item


class MesaViewSet(viewsets.ModelViewSet):
    """
    API endpoint para gestionar mesas y asignación de imágenes.
    """
    queryset = Mesa.objects.select_related('imagen_actual', 'imagen_actual__modulo').all().order_by("nombre")
    serializer_class = MesaSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = Mesa.objects.select_related('imagen_actual', 'imagen_actual__modulo').filter(grupo__isnull=False).order_by("nombre")
        if not _is_admin(self.request.user):
            queryset = queryset.filter(usuario=self.request.user)
        usuario_id = self.request.query_params.get('usuario', None)
        if usuario_id is not None:
            queryset = queryset.filter(usuario_id=usuario_id)
        return queryset

    def destroy(self, request, *args, **kwargs):
        """Elimina una mesa.

        Si tiene cola activa (EN_COLA/MOSTRANDO) o dispositivo vinculado,
        exige `?force=true` para confirmar. Las relaciones CASCADE limpian
        MesaQueueItem y PairingSession.
        """
        mesa = self.get_object()
        force = str(request.query_params.get('force', '')).lower() in ('true', '1', 'yes')

        has_active = mesa.queue_items.filter(status__in=ACTIVE_QUEUE_STATUSES).exists()
        has_device = bool(mesa.device_token_hash)
        if (has_active or has_device) and not force:
            return Response(
                {
                    'detail': (
                        'La mesa tiene cola activa o dispositivo vinculado. '
                        'Reintenta con ?force=true para confirmar el borrado.'
                    ),
                    'cola_activa': has_active,
                    'device_vinculado': has_device,
                },
                status=status.HTTP_409_CONFLICT,
            )

        return super().destroy(request, *args, **kwargs)

    @staticmethod
    def _queue_items_queryset(mesa):
        return (
            mesa.queue_items
            # El serializador lee el proyecto y el bastidor de cada modulo.
            .select_related('mesa', 'modulo', 'modulo__proyecto', 'modulo__grupo_bastidor', 'imagen')
            .prefetch_related(
                'modulo__detalles_fase',
                Prefetch(
                    'modulo__imagenes',
                    queryset=Imagen.objects.filter(activo=True).only(
                        'id', 'modulo_id', 'fase'
                    ),
                    to_attr='queue_active_images',
                ),
            )
            .all()
            .order_by('position')
        )

    @action(detail=True, methods=['get'])
    def queue_items(self, request, pk=None):
        """Get the work queue for a desk."""
        mesa = self.get_object()
        scale = _compute_dificultad_scale(request.user)
        serializer = MesaQueueItemSerializer(
            self._queue_items_queryset(mesa), many=True,
            context={'request': request, 'dificultad_scale': scale},
        )
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def colas(self, request):
        """Queues of every visible mesa in one response: {mesa_id: [items]}.

        The dashboard polls this every 5 s instead of one request per mesa.
        Optional ?ids=1,2,3 restricts the set. Before serialising, any mesa
        with nothing MOSTRANDO gets its first EN_COLA item promoted; that is
        the "auto-advance" the browser used to do from the poll, now done
        once and atomically on the server.

        Without the HECHO items: the dashboard drops them anyway and a busy
        line piles up hundreds of them (seconds per poll).
        """
        from api.models import MesaQueueStatus

        mesas = self.get_queryset()
        raw_ids = request.query_params.get('ids')
        if raw_ids:
            ids = [int(value) for value in raw_ids.split(',') if value.strip().isdigit()]
            mesas = mesas.filter(id__in=ids)
        scale = _compute_dificultad_scale(request.user)
        payload = {}
        for mesa in mesas:
            _promote_next_if_idle(mesa)
            payload[str(mesa.id)] = MesaQueueItemSerializer(
                self._queue_items_queryset(mesa).exclude(status=MesaQueueStatus.HECHO), many=True,
                context={'request': request, 'dificultad_scale': scale},
            ).data
        return Response(payload)

    @action(detail=True, methods=['get'])
    def current_item(self, request, pk=None):
        """Get the current item being shown on a desk."""
        mesa = self.get_object()
        from api.models import MesaQueueStatus
        item = (
            mesa.queue_items
            .select_related(
                'modulo', 'modulo__proyecto', 'imagen', 'mesa',
            )
            .prefetch_related(
                Prefetch(
                    'modulo__imagenes',
                    queryset=Imagen.objects.filter(activo=True).only(
                        'id', 'modulo_id', 'fase'
                    ),
                    to_attr='queue_active_images',
                )
            )
            .filter(status=MesaQueueStatus.MOSTRANDO)
            .first()
        )
        if item:
            serializer = MesaQueueItemSerializer(item, context={'request': request})
            return Response(serializer.data)
        return Response({'detail': 'No item currently showing'}, status=404)

    @action(detail=True, methods=['post', 'get'], permission_classes=[permissions.IsAuthenticated])
    def calibration(self, request, pk=None):
        """
        GET: Retrieve current calibration JSON for a mesa.
        POST: Save calibration JSON (corner positions) for a mesa.
        """
        mesa = self.get_object()
        
        if request.method == 'GET':
            return Response({
                'id': mesa.id,
                'nombre': mesa.nombre,
                'calibration_json': mesa.calibration_json
            })
        
        # POST: Save calibration
        calibration_data = request.data.get('calibration_json')
        if calibration_data is None:
            return Response(
                {'detail': 'calibration_json is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        mesa.calibration_json = calibration_data
        # Update calibration_json AND trigger auto_now for ultima_actualizacion
        mesa.save()
        
        return Response({
            'id': mesa.id,
            'nombre': mesa.nombre,
            'calibration_json': mesa.calibration_json,
            'message': 'Calibration saved successfully'
        })

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def set_index(self, request, pk=None):
        """
        Set current_image_index for a mesa from supervisor/visor context.
        Triggers mesa update timestamp so device SSE picks up the change.
        """
        mesa = self.get_object()
        en_pausa = _respuesta_si_en_pausa(mesa)
        if en_pausa:
            return en_pausa
        index = request.data.get('index')
        if index is None:
            return Response({'detail': 'Index required'}, status=400)
        try:
            mesa.current_image_index = int(index)
        except (TypeError, ValueError):
            return Response({'detail': 'Index must be an integer'}, status=400)

        if request.data.get('revision'):
            registrar_revision(mesa)
        mesa.save(update_fields=['current_image_index', 'ultima_actualizacion'])
        record_step(mesa, mesa.current_image_index)
        register_superior_demand_for_mesa(mesa)
        return Response({'status': 'ok', 'index': mesa.current_image_index})

    @action(detail=True, methods=['post'])
    def volver_anterior(self, request, pk=None):
        """Desde el visor del supervisor: vuelve al ultimo modulo terminado
        en la mesa si lo de ahora no ha pasado de su primera imagen."""
        mesa = self.get_object()
        en_pausa = _respuesta_si_en_pausa(mesa)
        if en_pausa:
            return en_pausa
        return _volver_al_anterior(mesa)


class PausaMesaViewSet(viewsets.ViewSet):
    """Pausas de mesa que pone Moden (api/pausas.py). Solo la oficina.

    - GET  /pausas-mesa/?usuario=<ferralla>  -> las que no han acabado
    - POST /pausas-mesa/  {mesas, tipo, motivo, inicio?, fin?, hora_desde?, hora_hasta?}
    - POST /pausas-mesa/{id}/terminar/        -> la reanuda (la programada, la quita)
    """
    permission_classes = [permissions.IsAuthenticated]

    @staticmethod
    def _solo_oficina(request):
        if not _is_admin(request.user):
            raise PermissionDenied('Solo Moden puede pausar mesas.')

    @staticmethod
    def _fecha_hora(valor):
        from django.utils.dateparse import parse_datetime

        if not valor:
            return None
        fecha = parse_datetime(str(valor))
        if fecha is None:
            raise ValidationError({'detail': 'Fecha y hora no válidas.'})
        return fecha if timezone.is_aware(fecha) else timezone.make_aware(fecha)

    def list(self, request):
        from api.pausas import resumen, vigentes

        self._solo_oficina(request)
        mesas = Mesa.objects.all()
        if request.query_params.get('usuario'):
            mesas = mesas.filter(usuario_id=request.query_params['usuario'])
        ahora = timezone.now()
        return Response([resumen(pausa, ahora) for pausa in vigentes(mesas, ahora)])

    def create(self, request):
        from django.utils.dateparse import parse_time
        from api.models import PausaMesa, PausaMesaTipo
        from api.pausas import resumen

        self._solo_oficina(request)
        datos = request.data
        try:
            ids = {int(mesa_id) for mesa_id in datos.get('mesas') or []}
        except (TypeError, ValueError):
            ids = set()
        mesas = list(Mesa.objects.filter(id__in=ids).order_by('id'))
        if not mesas or len(mesas) != len(ids):
            return Response({'detail': 'Elige las mesas que se paran.'}, status=status.HTTP_400_BAD_REQUEST)
        tipo = datos.get('tipo') or PausaMesaTipo.PUNTUAL
        if tipo not in PausaMesaTipo.values:
            return Response({'detail': 'Tipo de pausa no válido.'}, status=status.HTTP_400_BAD_REQUEST)
        ahora = timezone.now()
        campos = {
            'tipo': tipo, 'motivo': str(datos.get('motivo') or '').strip()[:200],
            'inicio': self._fecha_hora(datos.get('inicio')) or ahora, 'creada_por': request.user,
        }
        if tipo == PausaMesaTipo.DIARIA:
            desde = parse_time(str(datos.get('hora_desde') or ''))
            hasta = parse_time(str(datos.get('hora_hasta') or ''))
            if desde is None or hasta is None or desde == hasta:
                return Response({'detail': 'Pon a qué hora empieza y a qué hora acaba cada día.'},
                                status=status.HTTP_400_BAD_REQUEST)
            campos.update(hora_desde=desde, hora_hasta=hasta)
        else:
            fin = self._fecha_hora(datos.get('fin'))
            if fin is not None and (fin <= campos['inicio'] or fin <= ahora):
                return Response({'detail': 'La pausa tiene que acabar después de empezar.'},
                                status=status.HTTP_400_BAD_REQUEST)
            campos['fin'] = fin
        creadas = [PausaMesa.objects.create(mesa=mesa, **campos) for mesa in mesas]
        return Response([resumen(pausa, ahora) for pausa in creadas], status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def terminar(self, request, pk=None):
        from api.models import PausaMesa

        self._solo_oficina(request)
        pausa = PausaMesa.objects.filter(pk=pk).first()
        if pausa is None:
            return Response({'detail': 'Esa pausa ya no existe.'}, status=status.HTTP_404_NOT_FOUND)
        ahora = timezone.now()
        if pausa.inicio > ahora:
            # Programada y sin empezar: no queda nada que guardar.
            pausa.delete()
        elif pausa.fin is None or pausa.fin > ahora:
            pausa.fin = ahora
            pausa.save(update_fields=['fin'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class GrupoMesasViewSet(viewsets.ModelViewSet):
    """
    API endpoint para grupos operativos de tres mesas por ferralla.
    """
    queryset = GrupoMesas.objects.select_related('usuario', 'proyecto_actual').prefetch_related(
        'mesas', 'proyectos_cola__proyecto'
    ).all()
    serializer_class = GrupoMesasSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = GrupoMesas.objects.select_related('usuario', 'proyecto_actual').prefetch_related(
            'mesas', 'proyectos_cola__proyecto'
        ).all()
        if not _is_admin(self.request.user):
            queryset = queryset.filter(usuario=self.request.user)
        usuario_id = self.request.query_params.get('usuario')
        proyecto_id = self.request.query_params.get('proyecto_actual')
        if usuario_id is not None:
            queryset = queryset.filter(usuario_id=usuario_id)
        if proyecto_id is not None:
            queryset = queryset.filter(proyecto_actual_id=proyecto_id)
        return queryset.order_by('nombre')

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied

        usuario = serializer.validated_data.get('usuario')
        if not _is_admin(self.request.user):
            if usuario and usuario.id != self.request.user.id:
                raise PermissionDenied('No puedes crear grupos para otra ferralla')
            usuario = self.request.user

        grupo = serializer.save(usuario=usuario or self.request.user)
        grupo.ensure_default_mesas()

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied

        usuario = serializer.validated_data.get('usuario')
        if not _is_admin(self.request.user) and usuario and usuario.id != self.request.user.id:
            raise PermissionDenied('No puedes mover grupos a otra ferralla')
        previous_strategy = serializer.instance.estrategia_cola_superior
        nueva = serializer.validated_data.get('estrategia_cola_superior', previous_strategy)
        if (
            nueva == EstrategiaColaSuperior.MANUAL
            and previous_strategy != EstrategiaColaSuperior.MANUAL
            and not _is_admin(self.request.user)
            and _incidencia_orden_abierta(
                self.request.user, self.request.data.get('incidencia'), grupo_mesas=serializer.instance,
            ) is None
        ):
            # El orden manual de la superior, como el de los bastidores, solo
            # contando antes la incidencia.
            raise PermissionDenied(SUPERIOR_SIN_INCIDENCIA)
        with transaction.atomic():
            group = serializer.save()
            if group.estrategia_cola_superior != previous_strategy:
                if (
                    group.estrategia_cola_superior == EstrategiaColaSuperior.MANUAL
                    and previous_strategy != EstrategiaColaSuperior.MANUAL
                ):
                    group.estrategia_cola_superior_previa = previous_strategy
                    group.save(update_fields=['estrategia_cola_superior_previa'])
                reconcile_superior_queue_for_group(group)

    def perform_destroy(self, instance):
        # Evita dejar mesas huerfanas cuando se elimina un grupo operativo.
        with transaction.atomic():
            instance.mesas.all().delete()
            instance.delete()

    @action(detail=True, methods=['post'], url_path='mesas')
    def add_mesa(self, request, pk=None):
        """Crea una mesa nueva dentro del grupo.

        Body: {"tipo": "INFERIOR" | "SUPERIOR"}
        El indice es global por grupo (siguiente libre 1..N) y el
        nombre se genera como "Mesa N". El tipo solo afecta a como el
        planificador la usa; se puede cambiar luego con cambiar-tipos.
        """
        grupo = self.get_object()
        self._check_grupo_access(grupo)

        tipo = (request.data.get('tipo') or '').upper()
        if tipo not in (MesaTipo.INFERIOR, MesaTipo.SUPERIOR):
            return Response(
                {'detail': "tipo debe ser 'INFERIOR' o 'SUPERIOR'."},
                status=400,
            )

        with transaction.atomic():
            usados = set(grupo.mesas.values_list('indice', flat=True))
            siguiente_indice = 1
            while siguiente_indice in usados:
                siguiente_indice += 1

            mesa = Mesa.objects.create(
                nombre=f'Mesa {siguiente_indice}',
                usuario=grupo.usuario,
                grupo=grupo,
                tipo=tipo,
                indice=siguiente_indice,
            )

        return Response(MesaResumenGrupoSerializer(mesa).data, status=201)

    def _check_grupo_access(self, grupo):
        from rest_framework.exceptions import PermissionDenied
        if not _is_admin(self.request.user) and grupo.usuario_id != self.request.user.id:
            raise PermissionDenied('No puedes gestionar grupos de otra ferralla')

    @action(detail=True, methods=['get', 'post'], url_path='incidencias-orden')
    def incidencias_orden(self, request, pk=None):
        """POST {texto}: la ferralla cuenta por qué necesita ordenar a mano la
        mesa superior de esta línea; el id va con el cambio a orden manual y
        con cada movimiento de su cola. GET: las de la línea."""
        grupo = self.get_object()
        self._check_grupo_access(grupo)
        if request.method == 'GET':
            return Response([
                _incidencia_orden_data(i)
                for i in grupo.incidencias_orden.select_related('usuario', 'grupo_mesas')
            ])
        texto = _texto_incidencia_orden(request)
        if texto is None:
            return Response({'detail': INCIDENCIA_ORDEN_SIN_TEXTO}, status=status.HTTP_400_BAD_REQUEST)
        incidencia = IncidenciaOrden.objects.create(
            tipo=IncidenciaOrdenTipo.SUPERIOR,
            grupo_mesas=grupo,
            # Para verla en el admin con el proyecto que se estaba fabricando.
            proyecto=grupo.proyecto_actual,
            usuario=request.user,
            texto=texto,
        )
        return Response(_incidencia_orden_data(incidencia), status=status.HTTP_201_CREATED)

    def _replan_after_plan_change(self, grupo, user, proyecto=None, ignore_pin_modulo_ids=(), repartir=False):
        """Rebuild the grupo's queues from the persisted plan.

        Work in progress is not an anchor any more: every bastidor already
        queued stays on its mesa (pin) and every displaced phase keeps the
        image it was on, so the ferralla can reorder, split and merge
        freely. Superior work with photos or past the setup images is still
        preserved in place.

        ``repartir``: una mesa inferior acaba de entrar (activada o pasada a
        inferior). Lo no empezado se reparte por carga entre las inferiores;
        lo que se muestra, lo empezado y lo fijado a mano no se mueve.
        """
        # Cada bastidor se queda en la mesa donde ya estaba en cola: solo lo
        # mueven la ferralla (mesa/dividir), una mesa apagada o que entra, o "Planificar".
        progress, pins = capture_queue_progress(grupo, ignore_pin_modulo_ids, pin_queued=not repartir)
        anchored_ids = _collect_replan_anchor_ids_for_grupo(grupo)
        recycle = self._collect_recyclable_items(grupo, exclude_ids=anchored_ids)
        if proyecto is not None:
            _ensure_project_in_group_queue(grupo, proyecto)

        plan_summaries = []
        entries = list(
            grupo.proyectos_cola.select_related('proyecto').order_by('orden', 'id')
        )
        for entry in entries:
            plan_summaries.append(
                self._build_group_plan(
                    grupo,
                    entry.proyecto,
                    user,
                    append_mode=True,
                    mesa_pins=pins,
                    recycle=recycle,
                )
            )
        self._discard_recyclable_leftovers(recycle)
        reconcile_superior_queue_for_group(grupo)
        self._sync_proyecto_actual(grupo)
        apply_queue_progress(grupo, progress)
        return plan_summaries

    @staticmethod
    def _apply_mesa_changes(grupo, final_states):
        """Actualiza tipo y activa de las mesas del grupo segun
        ``final_states`` (dict mesa_id -> {'tipo': str, 'activa': bool}).
        El indice es global y no se toca.
        """
        for mesa in grupo.mesas.all():
            target = final_states.get(mesa.id)
            if not target:
                continue
            updates = []
            nuevo_tipo = target.get('tipo')
            nueva_activa = target.get('activa')
            if nuevo_tipo and nuevo_tipo != mesa.tipo:
                mesa.tipo = nuevo_tipo
                updates.append('tipo')
            if nueva_activa is not None and nueva_activa != mesa.activa:
                mesa.activa = nueva_activa
                updates.append('activa')
            if updates:
                mesa.save(update_fields=updates)

    @action(detail=True, methods=['post'], url_path='actualizar-mesas')
    def actualizar_mesas(self, request, pk=None):
        """Aplica cambios de tipo y/o activa a varias mesas en una sola
        llamada y replanifica una vez al final.

        Body: {"cambios": [
            {"mesa_id": int, "tipo": "INFERIOR"|"SUPERIOR", "activa": bool},
            ...
        ]}

        Items 'anclados' (bastidor INF en curso, item SUP con foto)
        permanecen en su mesa actual. El resto se borra y se
        redistribuye entre las mesas activas con la nueva
        configuracion. Atomico: si alguna validacion falla, no se
        aplica nada.
        """
        grupo = self.get_object()
        self._check_grupo_access(grupo)

        raw_cambios = request.data.get('cambios') or []
        if not isinstance(raw_cambios, list) or not raw_cambios:
            return Response(
                {'detail': "'cambios' debe ser una lista no vacia."}, status=400,
            )

        cambios_por_mesa = {}
        for entry in raw_cambios:
            if not isinstance(entry, dict):
                return Response({'detail': 'Cada cambio debe ser un objeto.'}, status=400)
            mesa_id = entry.get('mesa_id')
            if not isinstance(mesa_id, int):
                return Response({'detail': 'mesa_id debe ser entero.'}, status=400)

            target = {}
            if 'tipo' in entry:
                tipo = (entry.get('tipo') or '').upper()
                if tipo not in (MesaTipo.INFERIOR, MesaTipo.SUPERIOR):
                    return Response(
                        {'detail': "tipo debe ser 'INFERIOR' o 'SUPERIOR'."}, status=400,
                    )
                target['tipo'] = tipo
            if 'activa' in entry:
                activa = entry.get('activa')
                if not isinstance(activa, bool):
                    return Response(
                        {'detail': 'activa debe ser bool.'}, status=400,
                    )
                target['activa'] = activa
            if not target:
                return Response(
                    {'detail': 'Cada cambio debe incluir al menos tipo o activa.'},
                    status=400,
                )
            cambios_por_mesa[mesa_id] = target

        mesas_grupo = {mesa.id: mesa for mesa in grupo.mesas.all()}
        for mesa_id in cambios_por_mesa:
            if mesa_id not in mesas_grupo:
                return Response(
                    {'detail': f'La mesa {mesa_id} no pertenece a este grupo.'},
                    status=400,
                )

        # Estado final por mesa (incluye las que no cambian, con sus valores actuales).
        final_states = {
            mesa_id: {
                'tipo': cambios_por_mesa.get(mesa_id, {}).get('tipo', mesa.tipo),
                'activa': cambios_por_mesa.get(mesa_id, {}).get('activa', mesa.activa),
            }
            for mesa_id, mesa in mesas_grupo.items()
        }

        # Si no hay cambios efectivos, salimos sin tocar nada.
        has_changes = any(
            mesas_grupo[mid].tipo != s['tipo'] or mesas_grupo[mid].activa != s['activa']
            for mid, s in final_states.items()
        )
        if not has_changes:
            return Response({'detail': 'No hay cambios que aplicar.'}, status=400)

        # Una mesa que pasa a ser inferior activa tiene que recibir trabajo:
        # si no, todo se queda en las mesas donde ya estaba en cola.
        inferiores_antes = {
            mid for mid, mesa in mesas_grupo.items()
            if mesa.tipo == MesaTipo.INFERIOR and mesa.activa
        }
        entra_inferior = any(
            s['tipo'] == MesaTipo.INFERIOR and s['activa'] and mid not in inferiores_antes
            for mid, s in final_states.items()
        )

        with transaction.atomic():
            # Primero el nuevo estado de las mesas: asi el replanificado ya
            # sabe que mesas siguen siendo inferiores activas y mueve el
            # trabajo de las apagadas conservando la imagen en curso.
            self._apply_mesa_changes(grupo, final_states)
            # Una mesa que deja de ser inferior activa suelta los bastidores
            # que la ferralla habia fijado a ella.
            GrupoBastidor.objects.filter(
                mesa_preferida__in=grupo.mesas.exclude(tipo=MesaTipo.INFERIOR, activa=True),
            ).update(mesa_preferida=None)
            plan_summaries = self._replan_after_plan_change(grupo, request.user, repartir=entra_inferior)

        fresh = self._refresh_grupo_with_prefetch(grupo)
        serializer = self.get_serializer(fresh)
        return Response({
            'status': 'ok',
            'grupo': serializer.data,
            'plans': plan_summaries,
        })

    def _sync_proyecto_actual(self, grupo):
        """Mantiene GrupoMesas.proyecto_actual alineado con la cabeza de la cola."""
        head = grupo.proyectos_cola.order_by('orden', 'id').first()
        new_id = head.proyecto_id if head else None
        if grupo.proyecto_actual_id != new_id:
            grupo.proyecto_actual_id = new_id
            grupo.save(update_fields=['proyecto_actual'])

    def _refresh_grupo_with_prefetch(self, grupo):
        """Lee el grupo desde BD con prefetch fresco. Es necesario tras
        modificar proyectos_cola o mesas porque el cache de prefetch_related
        guardado por get_object() no se invalida automaticamente, y el
        serializer leeria valores stale (lista de cola vacia aunque acabes
        de añadir un proyecto, por ejemplo)."""
        return GrupoMesas.objects.select_related(
            'usuario', 'proyecto_actual'
        ).prefetch_related(
            'mesas', 'proyectos_cola__proyecto',
        ).get(id=grupo.id)

    @action(detail=True, methods=['post'], url_path='cola/add')
    def cola_add(self, request, pk=None):
        """Encola un proyecto en el sitio que le toca por fecha de montaje en obra."""
        grupo = self.get_object()
        self._check_grupo_access(grupo)

        proyecto_id = request.data.get('proyecto')
        if not proyecto_id:
            return Response({'detail': "Campo 'proyecto' requerido."}, status=400)
        try:
            proyecto = Proyecto.objects.get(pk=proyecto_id)
        except Proyecto.DoesNotExist:
            return Response({'detail': 'Proyecto no encontrado.'}, status=404)
        # Un fantasma solo vive en la planificacion de Moden.
        if proyecto.fantasma:
            if not _is_admin(request.user):
                return Response({'detail': 'Proyecto no encontrado.'}, status=404)
            return Response({'detail': 'Un proyecto en estudio no se pone en mesa: envíalo antes a la ferralla.'}, status=400)

        # Guardarrail: _plan_cola expulsa automaticamente proyectos sin
        # modulos pendientes. Sin esta validacion, anadir un proyecto
        # terminado a la cola produce un round-trip silencioso (anade y
        # quita) que en la UI se ve como 'no pasa nada'.
        has_pending = proyecto.modulos.filter(cerrado=False).filter(
            Q(inferior_hecho=False) | Q(superior_hecho=False)
        ).exists()
        if not has_pending and proyecto.modulos.exists():
            return Response(
                {'detail': 'Este proyecto no tiene modulos pendientes (todos fabricados o cerrados).'},
                status=400,
            )

        # Validaciones previas (geometria, equivalencias...): sin ellas el
        # proyecto no entra en produccion. El dashboard no lo ofrece; esto
        # cubre llamadas directas.
        from api.office import checks_bloqueantes_pendientes
        bloqueantes = checks_bloqueantes_pendientes(proyecto)
        if bloqueantes:
            return Response(
                {'detail': 'Este proyecto no puede entrar en produccion hasta completar: '
                           + ', '.join(bloqueantes) + '.'},
                status=400,
            )

        # Un proyecto nuevo primero se acepta desde notificaciones.
        if proyecto.aceptado_por_ferralla_at is None:
            return Response({'detail': 'Acepta el proyecto antes de ponerlo en mesa.'}, status=400)

        # La fecha de montaje en obra es de la ferralla: sin ella el
        # proyecto no entra en mesa (su card lo avisa en rojo).
        if proyecto.fecha_montaje_obra is None:
            return Response(
                {'detail': 'Ponle fecha de entrega en obra antes de ponerlo en mesa.'},
                status=400,
            )

        with transaction.atomic():
            if grupo.proyectos_cola.filter(proyecto=proyecto).exists():
                return Response({'detail': 'El proyecto ya esta en la cola.'}, status=400)
            # Entra por fecha de montaje en obra: delante del primero que
            # monte mas tarde, sin adelantar al que ya se fabrica (el
            # primero). Luego la ferralla lo arrastra donde quiera.
            cola = list(grupo.proyectos_cola.select_related('proyecto').order_by('orden', 'id'))
            posicion = len(cola)
            for indice, entrada in enumerate(cola):
                fecha = entrada.proyecto.fecha_montaje_obra
                if indice > 0 and fecha is not None and fecha > proyecto.fecha_montaje_obra:
                    posicion = indice
                    break
            cola.insert(posicion, GrupoMesasProyecto(grupo_mesas=grupo, proyecto=proyecto))
            for orden, entrada in enumerate(cola):
                if entrada.pk is None or entrada.orden != orden:
                    entrada.orden = orden
                    entrada.save()
            self._sync_proyecto_actual(grupo)

        # Auto-plan so the newly added project shows up in the mesa
        # queues without requiring a second click. Preserves in-flight
        # items thanks to _get_preserved_active_prefix.
        try:
            self._plan_cola(grupo, request.user)
        except ValidationError:
            # Planning issues (e.g. missing mesas) shouldn't roll back
            # the cola insertion — surface them on the next 'planificar'.
            pass

        fresh = self._refresh_grupo_with_prefetch(grupo)
        return Response(GrupoMesasSerializer(fresh).data)

    @action(detail=True, methods=['post'], url_path='cola/remove')
    def cola_remove(self, request, pk=None):
        """Quita un proyecto de la cola y limpia sus items activos en las
        mesas del grupo. Los items anclados (bastidor INF en curso o
        item SUP con foto) se preservan; el resto se borra. Tras la
        limpieza, replanifica los proyectos restantes en append para
        que rellenen el hueco.
        """
        grupo = self.get_object()
        self._check_grupo_access(grupo)

        proyecto_id = request.data.get('proyecto')
        if not proyecto_id:
            return Response({'detail': "Campo 'proyecto' requerido."}, status=400)

        with transaction.atomic():
            if not grupo.proyectos_cola.filter(proyecto_id=proyecto_id).exists():
                return Response({'detail': 'El proyecto no estaba en la cola.'}, status=404)

            # Borrar items activos del proyecto removido, preservando los
            # anclados para no perder trabajo en curso.
            progress, pins = capture_queue_progress(grupo)
            anchored_ids = _collect_anchored_item_ids_for_grupo(grupo)
            MesaQueueItem.objects.filter(
                mesa__grupo=grupo,
                modulo__proyecto_id=proyecto_id,
                status__in=ACTIVE_QUEUE_STATUSES,
            ).exclude(id__in=anchored_ids).delete()

            # Quitar el proyecto de la cola y compactar orden (0, 1, 2, ...).
            grupo.proyectos_cola.filter(proyecto_id=proyecto_id).delete()
            for index, entry in enumerate(grupo.proyectos_cola.order_by('orden', 'id')):
                if entry.orden != index:
                    entry.orden = index
                    entry.save(update_fields=['orden'])

            # Replan los proyectos restantes en append para que rellenen
            # los huecos liberados por los items borrados.
            entries = list(
                grupo.proyectos_cola.select_related('proyecto').order_by('orden', 'id')
            )
            for entry in entries:
                try:
                    self._build_group_plan(
                        grupo, entry.proyecto, request.user, append_mode=True, mesa_pins=pins,
                    )
                except Exception:
                    pass

            reconcile_superior_queue_for_group(grupo)
            self._sync_proyecto_actual(grupo)
            apply_queue_progress(grupo, progress)

        fresh = self._refresh_grupo_with_prefetch(grupo)
        return Response(GrupoMesasSerializer(fresh).data)

    @action(detail=True, methods=['post'], url_path='cola/reorder')
    def cola_reorder(self, request, pk=None):
        """Recibe {proyecto_ids: [...]} con el orden deseado y replanifica.

        Tras cambiar el orden numerico, borra los items activos no
        anclados de las mesas y replanifica todos los proyectos en el
        nuevo orden. Asi el nuevo head pasa a llenar la cola de las
        mesas inmediatamente. Items anclados (bastidor INF en curso o
        item SUP con foto) se quedan donde estaban.
        """
        grupo = self.get_object()
        self._check_grupo_access(grupo)

        proyecto_ids = request.data.get('proyecto_ids')
        if not isinstance(proyecto_ids, list):
            return Response({'detail': "Campo 'proyecto_ids' debe ser una lista."}, status=400)

        with transaction.atomic():
            existing = {e.proyecto_id: e for e in grupo.proyectos_cola.all()}
            if set(proyecto_ids) != set(existing.keys()):
                return Response(
                    {'detail': 'La lista de proyectos no coincide con la cola actual.'},
                    status=400,
                )

            # Aplicar nuevo orden a las entradas de cola.
            for index, proyecto_id in enumerate(proyecto_ids):
                entry = existing[proyecto_id]
                if entry.orden != index:
                    entry.orden = index
                    entry.save(update_fields=['orden'])
            self._sync_proyecto_actual(grupo)

            # Preserve-anchored + replan: borra activos no anclados de
            # las mesas y vuelve a planificar en el nuevo orden, asi el
            # head pasa a fabricarse primero.
            progress, pins = capture_queue_progress(grupo)
            anchored_ids = _collect_anchored_item_ids_for_grupo(grupo)
            MesaQueueItem.objects.filter(
                mesa__grupo=grupo,
                status__in=ACTIVE_QUEUE_STATUSES,
            ).exclude(id__in=anchored_ids).delete()

            entries = list(
                grupo.proyectos_cola.select_related('proyecto').order_by('orden', 'id')
            )
            for entry in entries:
                try:
                    self._build_group_plan(
                        grupo, entry.proyecto, request.user, append_mode=True, mesa_pins=pins,
                    )
                except Exception:
                    pass
            reconcile_superior_queue_for_group(grupo)
            apply_queue_progress(grupo, progress)

        fresh = self._refresh_grupo_with_prefetch(grupo)
        return Response(GrupoMesasSerializer(fresh).data)

    def _create_queue_for_mesa(self, mesa, modules, fase, user, module_group_map, group_offset=0,
                               start_position=0, has_active_items=False, recycle=None):
        """Materializa una secuencia planificada como items de cola.

        ``recycle`` ((modulo_id, fase) -> MesaQueueItem) reutiliza la fila que
        ya tenia esa fase en vez de crear otra: el item conserva su id, y con
        el la referencia que guardan el player y el dashboard.
        """
        created_items = []
        for index, modulo in enumerate(modules):
            plan_group_index = (
                (group_offset + module_group_map.get(modulo.id))
                if module_group_map.get(modulo.id) else None
            )
            status_value = 'MOSTRANDO' if (index == 0 and not has_active_items) else 'EN_COLA'
            existing = recycle.pop((modulo.id, fase), None) if recycle else None
            if existing is not None:
                existing.mesa = mesa
                existing.position = start_position + index
                existing.plan_group_index = plan_group_index
                existing.status = status_value
                existing.save(update_fields=['mesa', 'position', 'plan_group_index', 'status'])
                created_items.append(existing)
                continue
            item = MesaQueueItem.objects.create(
                mesa=mesa,
                modulo=modulo,
                fase=fase,
                imagen=None,
                position=start_position + index,
                plan_group_index=plan_group_index,
                status=status_value,
                assigned_by=user if user.is_authenticated else None,
            )
            created_items.append(item)

        return created_items

    @staticmethod
    def _collect_recyclable_items(grupo, exclude_ids=()):
        """Filas activas del grupo que el replanificado reutilizara.

        Se aparcan como EN_COLA mientras se recalcula: lo que se mostraba ya
        ha quedado en ``capture_queue_progress`` y se reasigna al final.
        """
        recycle = {}
        items = list(
            MesaQueueItem.objects.filter(
                mesa__grupo=grupo,
                status__in=ACTIVE_QUEUE_STATUSES,
            ).exclude(id__in=list(exclude_ids)).order_by('id')
        )
        for item in items:
            recycle[(item.modulo_id, item.fase)] = item
        if items:
            MesaQueueItem.objects.filter(
                id__in=[item.id for item in items],
            ).update(status=MesaQueueStatus.EN_COLA)
        return recycle

    @staticmethod
    def _discard_recyclable_leftovers(recycle):
        """Filas que ningun plan ha reutilizado: ya no hay trabajo para ellas."""
        leftover_ids = [item.id for item in recycle.values()]
        if leftover_ids:
            MesaQueueItem.objects.filter(id__in=leftover_ids).delete()
        recycle.clear()

    def _normalize_active_queue_for_mesa(self, mesa, preserved_items):
        normalized = []
        ordered_items = list(sorted(preserved_items, key=lambda item: item.position))
        previous_current_id = next(
            (
                item.id
                for item in ordered_items
                if item.status == MesaQueueStatus.MOSTRANDO
            ),
            None,
        )
        for index, item in enumerate(ordered_items):
            desired_status = 'MOSTRANDO' if index == 0 else 'EN_COLA'
            updates = []
            if item.position != index:
                item.position = index
                updates.append('position')
            if item.status != desired_status:
                item.status = desired_status
                updates.append('status')
            if updates:
                item.save(update_fields=updates)
            normalized.append(item)

        mesa.imagen_actual = normalized[0].imagen if normalized else None
        update_fields = ['imagen_actual', 'ultima_actualizacion']
        current_id = normalized[0].id if normalized else None
        if current_id != previous_current_id:
            mesa.current_image_index = 0
            update_fields.append('current_image_index')
        mesa.save(update_fields=update_fields)
        return normalized

    def _get_preserved_active_prefix(self, grupo):
        """Destructive mode: preserve only items whose bastidor group has
        at least one fully-completed module. Everything else (in-flight
        but not yet closed) gets wiped and re-planned. Used by the
        explicit 'Planificar ahora' button on the head project.

        Items are keyed by ``mesa_id`` so multiple mesas of the same
        ``tipo`` (e.g. INF1 and INF3) keep their work separate.
        """
        group_items = MesaQueueItem.objects.select_related('mesa', 'modulo').filter(mesa__grupo=grupo)
        active_items = group_items.filter(status__in=ACTIVE_QUEUE_STATUSES)
        completed_group_indexes = list(
            group_items.filter(
                plan_group_index__isnull=False,
                modulo__inferior_hecho=True,
                modulo__superior_hecho=True,
            ).values_list('plan_group_index', flat=True).distinct()
        )

        preserve_until = max(completed_group_indexes) if completed_group_indexes else None
        preserved_by_mesa = {}
        preserved_keys = set()

        if preserve_until is None:
            return preserve_until, preserved_by_mesa, preserved_keys

        preserved_items = active_items.filter(plan_group_index__lte=preserve_until).order_by('mesa_id', 'position')
        for item in preserved_items:
            preserved_keys.add((item.modulo_id, item.fase))
            preserved_by_mesa.setdefault(item.mesa_id, []).append(item)

        return preserve_until, preserved_by_mesa, preserved_keys

    def _get_all_active_prefix(self, grupo, exclude_ids=None):
        """Append mode: preserve every active queue item (EN_COLA /
        MOSTRANDO). New items just slot in at the tail. Used for
        planning subsequent projects of the cola and for auto-plan
        after cola/add.

        Items are keyed by ``mesa_id`` so multiple mesas of the same
        ``tipo`` keep their work separate. ``exclude_ids`` leaves out the
        rows a replan is about to recycle.
        """
        active_items = list(
            MesaQueueItem.objects.select_related('mesa', 'modulo').filter(
                mesa__grupo=grupo,
                status__in=ACTIVE_QUEUE_STATUSES,
            ).exclude(id__in=list(exclude_ids or [])).order_by('mesa_id', 'position')
        )
        preserved_by_mesa = {}
        preserved_keys = set()
        preserve_until = None

        for item in active_items:
            preserved_keys.add((item.modulo_id, item.fase))
            preserved_by_mesa.setdefault(item.mesa_id, []).append(item)
            if item.plan_group_index is not None:
                preserve_until = max(preserve_until or 0, item.plan_group_index)

        return preserve_until, preserved_by_mesa, preserved_keys

    @staticmethod
    def _build_plan_sequences(proyecto, num_inferiores, excluded_phase_keys=None,
                              group_index_offset=0, initial_loads_inf=None,
                              include_completed=False, mesa_pins=None):
        """Construye las secuencias de planificacion para N mesas inferiores.

        ``initial_loads_inf`` es una lista de longitud ``num_inferiores`` con
        la carga (numero de modulos preservados) que cada mesa inferior
        ya arrastra de pasadas anteriores. El balanceo se hace siempre
        sobre esas cargas vivas para que sucesivas planificaciones
        queden niveladas.

        ``mesa_pins`` (grupo_bastidor_id -> indice 0-based de mesa inferior)
        fija bastidores que ya tienen inferiores fabricados o en curso en
        una mesa: el balanceo no los cambia de sitio. Las partes de un
        bastidor dividido se reparten en mesas distintas.

        Devuelve un dict con:
        - ``inferior_sequences``: lista de N listas de Modulo, una por
          mesa inferior (orden coincide con la lista de mesas pasadas
          desde _build_group_plan).
        - ``superior_sequence``: lista plana de Modulo en el orden en
          que deben entrar a las mesas superiores (todavia sin repartir
          entre ellas).
        - ``group_summaries``: por cada bastidor agrupado, qué mesa
          inferior (por indice 0-based) lo recibe.
        - ``module_group_map``: modulo_id -> indice de grupo de bastidor.
        - ``planned_phase_keys``: pares (modulo_id, fase) que entran en
          este plan.
        """
        excluded_phase_keys = excluded_phase_keys or set()
        if num_inferiores < 0:
            raise ValueError('num_inferiores debe ser >= 0')
        if initial_loads_inf is None:
            initial_loads_inf = [0] * num_inferiores
        elif len(initial_loads_inf) != num_inferiores:
            raise ValueError('initial_loads_inf debe tener una entrada por mesa inferior')

        modulos = list(
            proyecto.modulos.select_related('grupo_bastidor')
            .prefetch_related('detalles_fase').all()
        )
        # Sin mesas inferiores activas la fase INFERIOR no se planifica:
        # los modulos pendientes de inferior se ignoran este pase.
        if include_completed:
            inferiors_pending = list(modulos) if num_inferiores > 0 else []
            superior_only_pending = list(modulos) if num_inferiores == 0 else []
            planned_phase_keys = {
                (modulo.id, fase)
                for modulo in modulos
                for fase in ('INFERIOR', 'SUPERIOR')
            }
        else:
            inferiors_pending = [
                modulo for modulo in modulos
                if num_inferiores > 0
                and not modulo.cerrado
                and not modulo.inferior_hecho
                and (modulo.id, 'INFERIOR') not in excluded_phase_keys
            ]
            superior_only_pending = [
                modulo for modulo in modulos
                if not modulo.cerrado
                and (modulo.inferior_hecho or num_inferiores == 0)
                and not modulo.superior_hecho
                and (modulo.id, 'SUPERIOR') not in excluded_phase_keys
            ]

            planned_phase_keys = {
                (modulo.id, 'INFERIOR') for modulo in inferiors_pending
            } | {
                (modulo.id, 'SUPERIOR')
                for modulo in modulos
                if not modulo.cerrado
                and not modulo.superior_hecho
                and (modulo.id, 'SUPERIOR') not in excluded_phase_keys
            }

        # La cola operativa lee los GrupoBastidor PERSISTIDOS (lo que el
        # admin ha agrupado/movido/reordenado via drag-drop) en vez de
        # recalcular agrupaciones desde cero. Asi taller fabrica lo que
        # admin ve. Se filtran solo los modulos inferior-pending y se
        # preservan en su orden_intra.
        pending_ids = {m.id for m in inferiors_pending}
        bastidor_groups = []  # [(GrupoBastidor|None, [Modulo, ...]), ...]
        if pending_ids:
            grupos_persistidos = list(
                proyecto.grupos_bastidor.prefetch_related('modulos')
                .order_by('indice', 'sufijo', 'id')
            )
            modulo_by_id = {m.id: m for m in modulos}
            for grupo in grupos_persistidos:
                # Modulos del grupo, pendientes inferior, en orden_intra.
                in_grupo = sorted(
                    [
                        modulo_by_id[gm.id] for gm in grupo.modulos.all()
                        if gm.id in pending_ids and gm.id in modulo_by_id
                    ],
                    key=lambda m: (m.orden_intra or 0, _natural_sort_key(m.nombre)),
                )
                if in_grupo:
                    bastidor_groups.append((grupo, in_grupo))

            # Modulos pendientes sin grupo persistido: se recalculan con la
            # misma logica dinamica de bastidor para no colapsar toda la cola
            # en una sola mesa cuando el proyecto aun no tiene grupos
            # materializados o ha quedado algun modulo fuera.
            ids_en_grupos = {m.id for _, g in bastidor_groups for m in g}
            huerfanos = [m for m in inferiors_pending if m.id not in ids_en_grupos]
            if huerfanos:
                bastidor_groups.extend(
                    (None, g) for g in _build_bastidor_groups(proyecto, huerfanos)
                )

        inferior_sequences = [[] for _ in range(num_inferiores)]
        group_summaries = []
        module_group_map = {}

        # El admin ordena los cards por criterio de fabricacion
        # (tipo/dificultad), asi que la cola operativa debe respetar ese
        # orden. El balanceo solo decide a que mesa va cada bastidor entero,
        # pero no puede adelantar bastidores grandes.
        ordered_bastidores = enumerate(bastidor_groups, start=1)

        loads = list(initial_loads_inf)
        mesa_pins = mesa_pins or {}
        family_targets = {}  # raiz_id -> mesas ya usadas por sus partes

        for original_index, (grupo_bastidor, modules_in_group) in ordered_bastidores:
            effective_index = group_index_offset + original_index
            reversed_group = list(reversed(modules_in_group))
            for module in modules_in_group:
                module_group_map[module.id] = effective_index

            pinned = mesa_pins.get(grupo_bastidor.id) if grupo_bastidor else None
            raiz_id = (
                (grupo_bastidor.dividido_de_id or grupo_bastidor.id)
                if grupo_bastidor else None
            )
            if pinned is not None and 0 <= pinned < num_inferiores:
                # Bastidor con inferiores hechos o en curso: no se mueve de mesa.
                target_idx = pinned
            else:
                candidates = list(range(num_inferiores))
                if raiz_id is not None:
                    # Las partes de un bastidor dividido van a mesas distintas.
                    used = family_targets.get(raiz_id, set())
                    free = [i for i in candidates if i not in used]
                    if free:
                        candidates = free
                # Mesa con menor carga; empate -> menor indice (mas a la izquierda).
                target_idx = min(candidates, key=lambda i: (loads[i], i))
            if raiz_id is not None:
                family_targets.setdefault(raiz_id, set()).add(target_idx)
            inferior_sequences[target_idx].extend(reversed_group)
            loads[target_idx] += len(modules_in_group)

            group_summaries.append({
                'group_index': effective_index,
                'grupo_bastidor_id': grupo_bastidor.id if grupo_bastidor else None,
                'target_inferior_idx': target_idx,
                'modules': [module.nombre for module in reversed_group],
            })

        superior_from_inferiors = _merge_inferior_sequences_for_superior([
            [
                module for module in seq
                if include_completed or (
                    not module.superior_hecho
                    and (module.id, 'SUPERIOR') not in excluded_phase_keys
                )
            ]
            for seq in inferior_sequences
        ])
        superior_ids = {module.id for module in superior_from_inferiors}
        standalone_superior = sorted(
            [
                modulo for modulo in superior_only_pending
                if modulo.id not in superior_ids
            ],
            key=lambda modulo: (-_get_inferior_difficulty(modulo), _natural_sort_key(modulo.nombre))
        )
        superior_sequence = superior_from_inferiors + standalone_superior
        for modulo in superior_sequence:
            module_group_map.setdefault(modulo.id, group_index_offset + len(group_summaries) + 1)

        return {
            'planned_phase_keys': planned_phase_keys,
            'group_summaries': group_summaries,
            'module_group_map': module_group_map,
            'inferior_sequences': inferior_sequences,
            'superior_sequence': superior_sequence,
        }

    @staticmethod
    def _bastidor_pins(proyecto, mesas_inf, extra_pins=None):
        """grupo_bastidor_id -> indice de mesa inferior donde ya se fabrica.

        Un bastidor con inferiores hechos en una mesa sigue en ella (la que
        mas lleva; empate, la mas reciente). ``extra_pins`` (mesa_id por
        bastidor, normalmente lo que se esta mostrando) tiene prioridad.
        """
        mesa_idx = {mesa.id: index for index, mesa in enumerate(mesas_inf)}
        pins = {}
        if not mesa_idx:
            return pins
        done_rows = (
            MesaQueueItem.objects.filter(
                mesa__in=mesas_inf,
                fase='INFERIOR',
                status=MesaQueueStatus.HECHO,
                modulo__proyecto=proyecto,
                modulo__grupo_bastidor__isnull=False,
            )
            .values('modulo__grupo_bastidor_id', 'mesa_id')
            .annotate(n=Count('id'), last=Max('done_at'))
            .order_by()
        )
        best = {}
        for row in done_rows:
            gid = row['modulo__grupo_bastidor_id']
            score = (row['n'], row['last'].timestamp() if row['last'] else 0)
            if gid not in best or score > best[gid][0]:
                best[gid] = (score, row['mesa_id'])
        for gid, (_, mesa_id) in best.items():
            pins[gid] = mesa_idx[mesa_id]
        for gid, mesa_id in (extra_pins or {}).items():
            if mesa_id in mesa_idx:
                pins[gid] = mesa_idx[mesa_id]
        # Lo que la ferralla ha llevado a una mesa a mano manda sobre todo.
        fijados = GrupoBastidor.objects.filter(
            proyecto=proyecto,
            mesa_preferida__in=mesas_inf,
        ).values_list('id', 'mesa_preferida_id')
        for gid, mesa_id in fijados:
            pins[gid] = mesa_idx[mesa_id]
        return pins

    @staticmethod
    def _division_del_ultimo(plan_data, initial_loads_inf, pins):
        """Las mesas inferiores acaban el proyecto a la vez: si con el reparto
        alguna acabaria antes (mas de un modulo de diferencia), el ultimo
        bastidor, si aun no se ha empezado, se reparte entre ellas (como el
        boton Dividir, pero con lo que le falta a cada mesa).

        Solo calcula, no toca nada: devuelve ``(bastidor, pendientes, partes,
        cargas_sin_el_ultimo)`` o None si no hay que dividirlo. ``partes``
        es cuantos modulos lleva cada parte, la raiz primero (la mayor)."""
        num = len(initial_loads_inf)
        if num < 2:
            return None
        cargas = [initial_loads_inf[i] + len(seq) for i, seq in enumerate(plan_data['inferior_sequences'])]
        if max(cargas) - min(cargas) <= 1:
            return None
        ultimo = next((s for s in reversed(plan_data['group_summaries']) if s.get('grupo_bastidor_id')), None)
        if ultimo is None:
            return None
        bastidor = GrupoBastidor.objects.filter(pk=ultimo['grupo_bastidor_id']).first()
        if (
            bastidor is None
            or bastidor.dividido_de_id is not None
            or bastidor.divisiones.exists()
            or bastidor.sin_division_automatica
            or bastidor.mesa_preferida_id is not None
            or bastidor.id in (pins or {})
        ):
            return None
        mostrando = set(MesaQueueItem.objects.filter(
            modulo__grupo_bastidor=bastidor, fase='INFERIOR', status=MesaQueueStatus.MOSTRANDO,
        ).values_list('modulo_id', flat=True))
        pendientes = [
            m for m in sorted(
                Modulo.objects.filter(grupo_bastidor=bastidor),
                key=lambda m: (m.orden_intra or 0, _natural_sort_key(m.nombre)),
            )
            if not m.inferior_hecho and not m.cerrado and m.id not in mostrando
        ]
        # Solo un bastidor sin empezar y entero en este plan.
        if len(pendientes) < 2 or len(pendientes) != len(ultimo['modules']):
            return None
        sin_ultimo = list(cargas)
        sin_ultimo[ultimo['target_inferior_idx']] -= len(pendientes)
        cuotas = [0] * num
        for _ in pendientes:
            mesa = min(range(num), key=lambda i: (sin_ultimo[i] + cuotas[i], i))
            cuotas[mesa] += 1
        # La raiz (que se planifica primero y va a la mesa mas libre) se lleva la mayor parte.
        partes = sorted((cuota for cuota in cuotas if cuota), reverse=True)
        if len(partes) < 2:
            return None
        return bastidor, pendientes, partes, sin_ultimo

    @classmethod
    def _dividir_el_ultimo_si_no_acaban_a_la_vez(cls, proyecto, plan_data, initial_loads_inf, pins):
        """Divide el ultimo bastidor si las mesas no acabarian a la vez
        (``_division_del_ultimo``). Devuelve True si lo divide."""
        division = cls._division_del_ultimo(plan_data, initial_loads_inf, pins)
        if division is None:
            return False
        bastidor, pendientes, partes, _ = division
        GrupoBastidorViewSet._repartir_en_partes(bastidor, pendientes, partes)
        return True

    def _build_group_plan(self, grupo, proyecto, user, append_mode=False, mesa_pins=None,
                          recycle=None, auto_dividir=False):
        grupo.ensure_default_mesas()
        grupo.refresh_from_db()
        recycle_ids = {item.id for item in recycle.values()} if recycle else set()

        # Mesas activas por tipo. El planner acepta cualquier N inferiores
        # y M superiores; si una fase no tiene mesas activas, se salta esa
        # fase silenciosamente (la usuaria puede fabricar solo INF o solo
        # SUP por lotes).
        mesas_inf = list(
            grupo.mesas.filter(tipo=MesaTipo.INFERIOR, activa=True).order_by('indice')
        )
        mesas_sup = list(
            grupo.mesas.filter(tipo=MesaTipo.SUPERIOR, activa=True).order_by('indice')
        )

        if append_mode:
            preserved_until, preserved_by_mesa, preserved_phase_keys = self._get_all_active_prefix(
                grupo, exclude_ids=recycle_ids,
            )
        else:
            preserved_until, preserved_by_mesa, preserved_phase_keys = self._get_preserved_active_prefix(grupo)
            if recycle:
                # Lo preservado se queda tal cual: no entra en el reciclaje.
                preserved_id_set = {
                    item.id for items in preserved_by_mesa.values() for item in items
                }
                for key in [k for k, item in recycle.items() if item.id in preserved_id_set]:
                    recycle.pop(key)
                recycle_ids -= preserved_id_set
        external_conflicts = MesaQueueItem.objects.select_related('mesa', 'modulo').filter(
            status__in=ACTIVE_QUEUE_STATUSES,
            modulo__proyecto=proyecto,
        ).exclude(mesa__grupo=grupo)

        external_phase_keys = {
            (item.modulo_id, item.fase)
            for item in external_conflicts
        }

        # Bastidores already reserved to another grupo-mesas are off-limits:
        # their modules must not enter this grupo's plan.
        reserved_elsewhere_modulo_ids = set(
            Modulo.objects.filter(
                proyecto=proyecto,
                grupo_bastidor__asignado_a__isnull=False,
            ).exclude(grupo_bastidor__asignado_a=grupo).values_list('id', flat=True)
        )
        reservation_phase_keys = set()
        for mid in reserved_elsewhere_modulo_ids:
            reservation_phase_keys.add((mid, 'INFERIOR'))
            reservation_phase_keys.add((mid, 'SUPERIOR'))
        # Bastidores en espera (sin acero cortado, etc.): fuera de las mesas
        # hasta que la ferralla o Moden los suelten.
        en_espera_ids = Modulo.objects.filter(
            proyecto=proyecto,
            grupo_bastidor__en_espera=True,
        ).values_list('id', flat=True)
        for mid in en_espera_ids:
            reservation_phase_keys.add((mid, 'INFERIOR'))
            reservation_phase_keys.add((mid, 'SUPERIOR'))

        # Seed inferior balancing with what each mesa already holds of THIS
        # project (preserved/in-flight). Each project is balanced on its own:
        # its steel is cut apart, so it never fills the gaps another left.
        initial_loads_inf = [
            sum(1 for item in preserved_by_mesa.get(mesa.id, []) if item.modulo.proyecto_id == proyecto.id)
            for mesa in mesas_inf
        ]

        pins = self._bastidor_pins(proyecto, mesas_inf, mesa_pins)
        argumentos_plan = dict(
            num_inferiores=len(mesas_inf),
            excluded_phase_keys=(
                preserved_phase_keys | external_phase_keys | reservation_phase_keys
            ),
            group_index_offset=preserved_until or 0,
            initial_loads_inf=initial_loads_inf,
            mesa_pins=pins,
        )
        plan_data = self._build_plan_sequences(proyecto, **argumentos_plan)
        if auto_dividir and self._dividir_el_ultimo_si_no_acaban_a_la_vez(proyecto, plan_data, initial_loads_inf, pins):
            plan_data = self._build_plan_sequences(proyecto, **argumentos_plan)
        # Mientras las inferiores no acaben el proyecto anterior, este entra en
        # cola sin mostrarse en ninguna mesa.
        espera = proyecto_en_espera(grupo, proyecto.id)

        # Spread the superior cola across M mesas (round-robin so loads
        # stay within +/- 1).
        superior_sequences_by_mesa = _distribute_superior_sequence(
            plan_data['superior_sequence'], len(mesas_sup),
        )

        skipped_external_conflicts = [
                f'{item.modulo.nombre} {item.fase} ya está en {item.mesa.nombre}'
            for item in external_conflicts[:5]
        ]

        with transaction.atomic():
            active_group_items = MesaQueueItem.objects.filter(
                mesa__grupo=grupo,
                status__in=ACTIVE_QUEUE_STATUSES,
            )
            preserved_ids = [
                item.id
                for items in preserved_by_mesa.values()
                for item in items
            ]
            keep_ids = set(preserved_ids) | recycle_ids
            if keep_ids:
                active_group_items.exclude(id__in=keep_ids).delete()
            else:
                active_group_items.delete()

            queues_payload = []

            # Mesas inferiores: una secuencia por mesa, en el orden de
            # mesas_inf (que ya esta ordenada por indice).
            for mesa, sequence in zip(mesas_inf, plan_data['inferior_sequences']):
                preserved_for_mesa = self._normalize_active_queue_for_mesa(
                    mesa, preserved_by_mesa.get(mesa.id, []),
                )
                created = self._create_queue_for_mesa(
                    mesa, sequence, 'INFERIOR', user,
                    plan_data['module_group_map'],
                    start_position=len(preserved_for_mesa),
                    has_active_items=bool(preserved_for_mesa) or espera,
                    recycle=recycle,
                )
                items = preserved_for_mesa + created
                queues_payload.append({
                    'mesa_id': mesa.id,
                    'mesa_nombre': mesa.nombre,
                    'tipo': mesa.tipo,
                    'indice': mesa.indice,
                    'modulos': [item.modulo.nombre for item in items],
                })

            # Mesas superiores: distribuir la cola superior global entre
            # ellas (round-robin) y crear los items por mesa.
            for mesa, sequence in zip(mesas_sup, superior_sequences_by_mesa):
                preserved_for_mesa = self._normalize_active_queue_for_mesa(
                    mesa, preserved_by_mesa.get(mesa.id, []),
                )
                created = self._create_queue_for_mesa(
                    mesa, sequence, 'SUPERIOR', user,
                    plan_data['module_group_map'],
                    start_position=len(preserved_for_mesa),
                    has_active_items=bool(preserved_for_mesa),
                    recycle=recycle,
                )
                items = preserved_for_mesa + created
                queues_payload.append({
                    'mesa_id': mesa.id,
                    'mesa_nombre': mesa.nombre,
                    'tipo': mesa.tipo,
                    'indice': mesa.indice,
                    'modulos': [item.modulo.nombre for item in items],
                })

            for mesa in (*mesas_inf, *mesas_sup):
                current_item = mesa.queue_items.filter(status=MesaQueueStatus.MOSTRANDO).order_by('position').first()
                mesa.imagen_actual = current_item.imagen if current_item else None
                previous_current_id = next(
                    (
                        item.id
                        for item in preserved_by_mesa.get(mesa.id, [])
                        if item.status == MesaQueueStatus.MOSTRANDO
                    ),
                    None,
                )
                current_id = current_item.id if current_item else None
                update_fields = ['imagen_actual', 'ultima_actualizacion']
                if current_id != previous_current_id or current_item is None:
                    mesa.current_image_index = 0
                    update_fields.append('current_image_index')
                mesa.save(update_fields=update_fields)

            # Reserve the GrupoBastidor rows that now have modules in this
            # grupo's plan. Other grupos won't touch them on subsequent
            # planificar calls until this grupo releases them (eg. via
            # release endpoint, TBD).
            planned_modulo_ids = set()
            for seq in plan_data['inferior_sequences']:
                planned_modulo_ids.update(m.id for m in seq)
            planned_modulo_ids.update(m.id for m in plan_data['superior_sequence'])
            if planned_modulo_ids:
                reserved_bastidor_ids = set(
                    Modulo.objects.filter(
                        id__in=planned_modulo_ids,
                        grupo_bastidor__isnull=False,
                    ).values_list('grupo_bastidor_id', flat=True)
                )
                if reserved_bastidor_ids:
                    GrupoBastidor.objects.filter(
                        id__in=reserved_bastidor_ids,
                        asignado_a__isnull=True,
                    ).update(asignado_a=grupo)

        # Annotate bastidor groups with the resolved target mesa so the
        # UI can present "este bastidor va a INF3" sin tener que mapear
        # indices a mesas.
        bastidor_groups_payload = []
        for summary in plan_data['group_summaries']:
            mesa = mesas_inf[summary['target_inferior_idx']]
            bastidor_groups_payload.append({
                'group_index': summary['group_index'],
                'modules': summary['modules'],
                'target_mesa': {
                    'id': mesa.id,
                    'nombre': mesa.nombre,
                    'tipo': mesa.tipo,
                    'indice': mesa.indice,
                },
            })

        return {
            'project_id': proyecto.id,
            'project_name': proyecto.nombre,
            'preserved_until_group': preserved_until,
            'bastidor_groups': bastidor_groups_payload,
            'queues': queues_payload,
        }

    def _plan_cola(self, grupo, user):
        """Plans every project queued on the grupo, in order.

        - The head project runs in destructive mode: non-completed queue
          items are wiped and re-planned (so re-clicking 'Planificar
          ahora' really recomputes).
        - Subsequent projects run in append mode: they preserve everything
          active and just slot in at the tail.
        - Projects whose modules are all done are removed from the cola
          before planning, so a finished P1 doesn't keep blocking P2
          from becoming the visible head.
        """
        from rest_framework.exceptions import PermissionDenied

        # Drop completed projects from the cola so the head is always
        # a project that still has work left.
        dropped_ids = []
        for entry in list(grupo.proyectos_cola.select_related('proyecto').order_by('orden', 'id')):
            has_pending = entry.proyecto.modulos.filter(
                cerrado=False,
            ).filter(
                Q(inferior_hecho=False) | Q(superior_hecho=False),
            ).exists()
            if not has_pending:
                dropped_ids.append(entry.id)
        if dropped_ids:
            grupo.proyectos_cola.filter(id__in=dropped_ids).delete()
            for index, entry in enumerate(grupo.proyectos_cola.order_by('orden', 'id')):
                if entry.orden != index:
                    entry.orden = index
                    entry.save(update_fields=['orden'])

        entries = list(
            grupo.proyectos_cola.select_related('proyecto').order_by('orden', 'id')
        )
        for entry in entries:
            if not _is_admin(user) and not _de_la_ferralla(user, entry.proyecto):
                raise PermissionDenied('No puedes planificar proyectos de otra ferralla')

        progress, pins = capture_queue_progress(grupo)
        recycle = self._collect_recyclable_items(grupo)
        plan_summaries = []
        for position, entry in enumerate(entries):
            append_mode = position > 0
            plan_summaries.append(
                self._build_group_plan(
                    grupo, entry.proyecto, user, append_mode=append_mode,
                    mesa_pins=pins, recycle=recycle, auto_dividir=True,
                )
            )
        self._discard_recyclable_leftovers(recycle)
        reconcile_superior_queue_for_group(grupo)
        apply_queue_progress(grupo, progress)
        return plan_summaries

    @action(detail=True, methods=['post'], url_path='planificar')
    def planificar(self, request, pk=None):
        from rest_framework.exceptions import PermissionDenied

        grupo = self.get_object()

        # Back-compat: if the body carries a proyecto, make sure it's
        # in the cola (push it to the head if missing) so the planner
        # picks it up naturally.
        explicit_id = request.data.get('proyecto_id') or request.data.get('proyecto')
        if explicit_id:
            try:
                proyecto = Proyecto.objects.get(id=int(explicit_id))
            except (TypeError, ValueError, Proyecto.DoesNotExist):
                raise ValidationError({'proyecto_id': 'Proyecto inválido'})
            if not _is_admin(request.user) and not _de_la_ferralla(request.user, proyecto):
                raise PermissionDenied('No puedes planificar proyectos de otra ferralla')
            if proyecto.fantasma:
                raise PermissionDenied('Un proyecto fantasma no se pone en mesa.')
            with transaction.atomic():
                existing = grupo.proyectos_cola.filter(proyecto=proyecto).first()
                if existing is None:
                    last = grupo.proyectos_cola.order_by('-orden').first()
                    next_orden = (last.orden + 1) if last else 0
                    GrupoMesasProyecto.objects.create(
                        grupo_mesas=grupo, proyecto=proyecto, orden=next_orden,
                    )

        plan_summaries = self._plan_cola(grupo, request.user)
        self._sync_proyecto_actual(grupo)

        fresh = self._refresh_grupo_with_prefetch(grupo)
        serializer = self.get_serializer(fresh)
        return Response({
            'status': 'ok',
            'grupo': serializer.data,
            'plans': plan_summaries,
            # Keep the legacy 'plan' key populated (head project) so old
            # clients don't break while they migrate.
            'plan': plan_summaries[0] if plan_summaries else None,
        })


def _parse_iso_date(value, default):
    from datetime import date
    if not value:
        return default
    try:
        parts = str(value).split('-')
        if len(parts) != 3:
            return default
        return date(int(parts[0]), int(parts[1]), int(parts[2]))
    except (TypeError, ValueError):
        return default


def _compute_dificultad_scale(user, fallback_detalles=None, proyecto_id=None):
    """
    Computes the scale factor that maps the user's mean raw dificultad
    to 100. Used by both the stats endpoint and the mesa queue items
    so dificultad values in the UI share the same reference.
    """
    qs = DetalleModuloFase.objects.select_related('modulo')
    if proyecto_id:
        qs = qs.filter(modulo__proyecto_id=proyecto_id)
    if user is not None and not (user.is_staff or user.is_superuser):
        qs = qs.filter(modulo__proyecto__usuario=user, modulo__proyecto__fantasma=False)
    detalles = list(qs)
    if not detalles and fallback_detalles:
        detalles = list(fallback_detalles)
    if not detalles:
        return 1.0
    total = 0.0
    for d in detalles:
        total += _compute_dificultad(d)
    mean_raw = total / len(detalles) if total > 0 else 0
    return 100.0 / mean_raw if mean_raw > 0 else 1.0


def _compute_dificultad(detalle):
    """Mirror of DetalleModuloFase.dificultad_calculada, tolerant to None.

    Time units: cut=1, weld=2, color ribbon=1.5 (only SUPERIOR).
    Each element: welds = (count*2 + meters) * multiplier, where
    multiplier is 1 for refuerzos, 3 for separadores, 4 for zunchos/punzos.
    Separadores/zunchos/punzos only count on INFERIOR phase. Weight /100.
    """
    def _num(value):
        if value is None or value == '':
            return Decimal('0')
        try:
            return Decimal(value)
        except (TypeError, InvalidOperation):
            return Decimal('0')

    cortes = _num(detalle.cantidad_cortes)
    is_sup = detalle.fase == 'SUPERIOR'

    def _welds(count, meters, multiplier):
        return (count * Decimal('2') + meters) * multiplier

    welds = Decimal('0')
    welds += _welds(_num(detalle.cantidad_refuerzos), _num(detalle.metros_refuerzos), Decimal('1'))
    if not is_sup:
        sep_count = _num(detalle.cantidad_separadores)
        sep_meters = _num(detalle.metros_separadores)
        if sep_meters <= 0 and sep_count > 0:
            sep_meters = sep_count * Decimal('2')
        welds += _welds(sep_count, sep_meters, Decimal('3'))
        welds += _welds(_num(detalle.cantidad_zunchos), _num(detalle.metros_zunchos), Decimal('4'))
        welds += _welds(_num(detalle.cantidad_punzos), _num(detalle.metros_punzos), Decimal('4'))

    time_units = cortes * Decimal('1') + welds * Decimal('2')

    # Color ribbons: only SUPERIOR, count non-'x' chars in modulo code.
    if is_sup and detalle.modulo and detalle.modulo.codigos_color:
        ribbons = sum(1 for c in detalle.modulo.codigos_color if c and c.lower() != 'x')
        time_units += Decimal(ribbons) * Decimal('1.5')

    # Weight component (normalized /100).
    peso = Decimal('0')
    values = [
        detalle.peso_malla_final_kg,
        detalle.peso_refuerzos_kg,
        detalle.peso_zunchos_kg,
        detalle.peso_separadores_kg,
        detalle.peso_punzos_kg,
    ]
    for v in values:
        if v is not None:
            try:
                peso += Decimal(v)
            except (TypeError, InvalidOperation):
                pass
    return float(time_units + peso / Decimal('100'))


# Por debajo de esto no se ha fabricado un panel: se ha marcado hecho en
# bloque o nada mas aparecer en la mesa. No cuenta como tiempo.
TIEMPO_PANEL_MINIMO_S = 120


def _tiempos_fabricacion(items, jornada):
    """Trabajo por fase hecha, en minutos, y lo que estuvo parada en la mesa.

    ``jornada`` es una ``api.turnos.Jornada`` que cubre los items. Medido
    (fases con registro, ver ``_fase_medida``): suma de los huecos entre
    senales. Un hueco de hasta ``UMBRAL_EVENTOS`` es trabajo; hasta
    ``TOLERANCIA_SIN_PULSAR`` es "sin pulsar" (trabajo sin pasar diapositiva:
    cuenta); mas, o tras una PAUSA, es parado. Parado = reloj (primera senal ->
    hecho) - trabajo, partido en dentro y fuera de turno; ``pernocto`` si algun
    hueco pasa de 8 h. Aproximado (fases sin registro util): tiempo de turno
    desde la fase anterior de la misma mesa en el mismo turno (o el inicio del
    turno), con tope; ahi no se sabe lo parado.
    Menos de ``TIEMPO_PANEL_MINIMO_S`` no cuenta.
    Devuelve ``{item_id: (minutos, medido, detalle)}`` con detalle =
    {sin_pulsar_min, parado_min, parado_turno_min, parado_fuera_min, pernocto}
    (None si aproximado).
    """
    items = [it for it in items if it.done_at is not None and it.mesa_id is not None]
    if not items:
        return {}
    eventos = {}
    for ev in EventoFabricacion.objects.filter(item_id__in=[it.id for it in items]).order_by('at', 'id'):
        eventos.setdefault(ev.item_id, []).append(ev)

    def mismo_turno(desde, hasta):
        tramo_desde, tramo_hasta = jornada.tramo_de(desde), jornada.tramo_de(hasta)
        if tramo_desde is not None and tramo_hasta is not None:
            return tramo_desde == tramo_hasta
        return jornada.dia_de(desde) == jornada.dia_de(hasta)

    tope = {'INFERIOR': 60 * 60, 'SUPERIOR': 45 * 60}
    result = {}
    by_mesa = {}
    for it in sorted(items, key=lambda i: (i.done_at, i.id)):
        by_mesa.setdefault(it.mesa_id, []).append(it)

    for mesa_items in by_mesa.values():
        previous_done = None
        for it in mesa_items:
            evs = eventos.get(it.id, [])
            medido = _fase_medida(evs, it.done_at, jornada) if evs else None
            if medido is not None:
                result[it.id] = medido
            elif not any(ev.tipo == EventoFabricacionTipo.PASO for ev in evs):
                # Sin registro util (como mucho el INICIO automatico): se aproxima.
                if previous_done is not None and mismo_turno(previous_done, it.done_at):
                    start = previous_done
                else:
                    tramo_hecho = jornada.tramo_de(it.done_at)
                    start = tramo_hecho.inicio if tramo_hecho is not None else None
                seconds = min(jornada.segundos_entre(start, it.done_at), tope.get(it.fase, tope['INFERIOR']))
                if seconds >= TIEMPO_PANEL_MINIMO_S:
                    result[it.id] = (seconds / 60.0, False, None)
            previous_done = it.done_at
    return result


def _fase_medida(evs, done_at, jornada):
    """Tiempo medido de una fase con registro: ``(minutos, True, detalle)``, o
    None si no llega al minimo. Senales: pasos, pausas, el fin y el hecho; el
    INICIO solo si el operario siguio dentro de la tolerancia (si no, es el
    player, que avanzo solo al cerrar la fase anterior). Tras una PAUSA la fase
    no esta en pantalla: ese hueco es parado por corto que sea."""
    from api.actividad import TOLERANCIA_SIN_PULSAR, UMBRAL_EVENTOS

    senales = [(ev.at, ev.tipo) for ev in evs if ev.tipo != EventoFabricacionTipo.INICIO] + [(done_at, 'HECHO')]
    for indice, ev in enumerate(evs):
        if ev.tipo != EventoFabricacionTipo.INICIO:
            continue
        siguiente = evs[indice + 1].at if indice + 1 < len(evs) else done_at
        if siguiente - ev.at <= TOLERANCIA_SIN_PULSAR:
            senales.append((ev.at, ev.tipo))
    senales = sorted(set(senales))
    trabajo = sin_pulsar = 0.0
    parado_turno = parado_fuera = 0.0
    pernocto = False
    for (antes, tipo_antes), (despues, _tipo) in zip(senales, senales[1:]):
        hueco = (despues - antes).total_seconds()
        if tipo_antes != EventoFabricacionTipo.PAUSA and despues - antes <= TOLERANCIA_SIN_PULSAR:
            trabajo += hueco
            if despues - antes > UMBRAL_EVENTOS:
                sin_pulsar += hueco
            continue
        en_turno = jornada.segundos_entre(antes, despues)
        parado_turno += en_turno
        parado_fuera += hueco - en_turno
        if hueco > 8 * 3600:
            pernocto = True
    if trabajo < TIEMPO_PANEL_MINIMO_S:
        return None
    return (trabajo / 60.0, True, {
        'sin_pulsar_min': round(sin_pulsar / 60.0, 1),
        'parado_min': round((parado_turno + parado_fuera) / 60.0, 1),
        'parado_turno_min': round(parado_turno / 60.0, 1),
        'parado_fuera_min': round(parado_fuera / 60.0, 1),
        'pernocto': pernocto,
    })


def _objetivo_del_turno(esperado, jornada, desde, hasta, turno):
    """Con un turno elegido, el objetivo de cada dia laborable se reparte entre
    los turnos que empiezan ese dia, y el del turno elegido se ve el dia en
    que acaba (como su produccion). Manana + Noche suman el objetivo del dia."""
    if turno is None or not esperado.get('por_dia'):
        return esperado
    por_dia = esperado['por_dia']
    empiezan = {}
    for tramo in jornada.tramos:
        empiezan.setdefault(tramo.fecha.isoformat(), []).append(tramo)
    propio = {}
    for tramo in jornada.tramos:
        if tramo.turno.indice != turno.indice or not (desde <= tramo.dia_fin <= hasta):
            continue
        inicio = tramo.fecha.isoformat()
        parte = por_dia.get(inicio, 0.0) / len(empiezan[inicio])
        dia = tramo.dia_fin.isoformat()
        propio[dia] = round(propio.get(dia, 0.0) + parte, 1)
    total = sum(propio.values())
    return {
        **esperado,
        'modulos_esperados': int(round(total + 1e-9)) if total or not esperado.get('proyectos_sin_objetivo') else None,
        'por_dia': propio,
    }


def _resumen_tiempos(valores):
    """``{mediana_min, media_min, paneles, medidos, parado_min}`` for a list of
    (minutes, measured[, detail]); ``parado_min`` is the median of what the
    measured ones stood still on the table (None when none was measured)."""
    import statistics
    minutos = [round(v[0], 1) for v in valores]
    parados = [v[2]['parado_min'] for v in valores if len(v) > 2 and v[2] and v[2].get('parado_min') is not None]
    return {
        'mediana_min': round(statistics.median(minutos), 1) if minutos else None,
        'media_min': round(sum(minutos) / len(minutos), 1) if minutos else None,
        'paneles': len(minutos),
        'medidos': sum(1 for v in valores if v[1]),
        'parado_min': round(statistics.median(parados), 1) if parados else None,
    }


def _resumen_edificio(edificio, modulos_detalle):
    """Cabecera de estadisticas de un edificio y una fila por forjado.

    Las columnas de kilos y modulos del periodo salen del detalle por modulo
    ya calculado; los totales, de todos sus modulos.
    """
    from django.db.models import Count, Q

    periodo = {}
    for fila in modulos_detalle:
        datos = periodo.setdefault(fila['proyecto_id'], {'modulos': 0, 'peso_kg': 0.0, 'desperdicio_kg': 0.0})
        datos['modulos'] += 1
        datos['peso_kg'] += float(fila.get('peso_kg') or 0)
        datos['desperdicio_kg'] += float(fila.get('desperdicio_kg') or 0)
    forjados = []
    for forjado in sorted(
        edificio.forjados.annotate(
            _total=Count('modulos', distinct=True),
            _hechos=Count('modulos', distinct=True, filter=Q(modulos__completado_at__isnull=False)),
        ),
        key=lambda p: (p.orden_planta, p.nombre),
    ):
        datos = periodo.get(forjado.id, {})
        forjados.append({
            'id': forjado.id,
            'nombre': forjado.nombre,
            'planta': forjado.planta_etiqueta,
            'fecha_montaje': forjado.fecha_montaje.isoformat() if forjado.fecha_montaje else None,
            'modulos_total': max(forjado._total, forjado.modulos_previstos or 0),
            'modulos_completados': forjado._hechos,
            'modulos_periodo': datos.get('modulos', 0),
            'peso_kg': round(datos.get('peso_kg', 0.0), 1),
            'desperdicio_kg': round(datos.get('desperdicio_kg', 0.0), 1),
            'archivado': bool(forjado.archivado_at),
        })
    montajes = [f['fecha_montaje'] for f in forjados if f['fecha_montaje']]
    return {
        'tipo': 'edificio',
        'id': edificio.id,
        'nombre': edificio.nombre,
        'modulos_total': sum(f['modulos_total'] for f in forjados),
        'modulos_completados': sum(f['modulos_completados'] for f in forjados),
        'fecha_montaje': max(montajes) if montajes else None,
        'forjados': forjados,
    }


class ProductionStatsView(APIView):
    """
    Aggregated production stats for the statistics dashboard.

    Query params:
    - from: YYYY-MM-DD (default: today, local time)
    - to:   YYYY-MM-DD (default: same as from)
    - proyecto: project id to scope the stats (optional)
    - usuario: solo la oficina, una ferralla vista como la ve ella (optional)
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from datetime import date, timedelta
        from django.utils import timezone

        today = timezone.localdate()
        from_date = _parse_iso_date(request.query_params.get('from'), today)
        to_date = _parse_iso_date(request.query_params.get('to'), from_date)
        proyecto_id = request.query_params.get('proyecto')
        edificio_id = request.query_params.get('edificio')
        current_tz = timezone.get_current_timezone()

        # De quien son las estadisticas: la ferralla, las suyas; la oficina,
        # todas o, con ?usuario=, las de una ferralla tal como las ve ella
        # (sus proyectos sin los en estudio, su horario y sus mesas).
        ferralla_vista = None if _is_admin(request.user) else request.user
        elegida = request.query_params.get('usuario')
        if ferralla_vista is None and elegida:
            ferralla_vista = User.objects.filter(
                pk=int(elegida) if str(elegida).isdigit() else None, is_staff=False, is_superuser=False,
            ).first()
            if ferralla_vista is None:
                raise NotFound('Ferralla no encontrada.')

        # Estadisticas de un proyecto o de un edificio (todos sus forjados):
        # solo lo suyo y, con rango=proyecto|edificio, desde su primera fase o
        # modulo terminado hasta hoy, empezara cuando empezara.
        proyecto_filtrado = None
        edificio_filtrado = None
        alcance_ids = None
        if edificio_id:
            from api.models import Edificio
            edificios_visibles = Edificio.objects.filter(pk=edificio_id) if str(edificio_id).isdigit() else Edificio.objects.none()
            if not _is_admin(request.user):
                edificios_visibles = edificios_visibles.filter(usuario=request.user)
            edificio_filtrado = edificios_visibles.first()
            alcance_ids = list(edificio_filtrado.forjados.values_list('id', flat=True)) if edificio_filtrado else []
            proyecto_id = None
        elif proyecto_id:
            proyectos_visibles = Proyecto.objects.filter(pk=proyecto_id)
            if not _is_admin(request.user):
                proyectos_visibles = proyectos_visibles.filter(usuario=request.user, fantasma=False)
            # Un proyecto ajeno o inexistente no da error: simplemente no hay datos.
            proyecto_filtrado = proyectos_visibles.first()
            alcance_ids = [int(proyecto_id)] if str(proyecto_id).isdigit() else []
        if alcance_ids and request.query_params.get('rango') in ('proyecto', 'edificio') and (proyecto_filtrado or edificio_filtrado):
            inicios = [
                Modulo.objects.filter(proyecto_id__in=alcance_ids, completado_at__isnull=False)
                .order_by('completado_at').values_list('completado_at', flat=True).first(),
                MesaQueueItem.objects.filter(
                    modulo__proyecto_id__in=alcance_ids, status=MesaQueueStatus.HECHO, done_at__isnull=False,
                ).order_by('done_at').values_list('done_at', flat=True).first(),
            ]
            inicios = [inicio for inicio in inicios if inicio is not None]
            from_date = timezone.localtime(min(inicios), current_tz).date() if inicios else today
            to_date = max(today, from_date)

        # Horario de la ferralla que se mira: sus turnos y sus festivos.
        profile_user = None
        if _is_admin(request.user) and edificio_filtrado is not None and edificio_filtrado.usuario_id:
            profile_user = edificio_filtrado.usuario
        if _is_admin(request.user) and proyecto_id:
            proyecto = Proyecto.objects.select_related('usuario__profile').filter(id=proyecto_id).first()
            if proyecto and proyecto.usuario:
                profile_user = proyecto.usuario
        if profile_user is None and ferralla_vista is not None:
            profile_user = ferralla_vista
        if profile_user is not None and hasattr(profile_user, 'profile'):
            profile = profile_user.profile
        else:
            profile = None
        from api.planning import annotated_projects, demand_summary, festivos_de, period_target_summary
        from api.turnos import Jornada, turnos_de, vigencias_de
        # Festivos de la ferralla (y los de todas): no son dias de trabajo.
        festivos = festivos_de(profile_user.id if profile_user is not None else None)
        turnos = turnos_de(profile)
        turno_param = request.query_params.get('turno')
        turno_sel = next((t for t in turnos if str(t.indice) == str(turno_param)), None) if turno_param not in (None, '') else None
        contexto_dias = 14
        # Cada dia, con los turnos (horario y personas) que tenia ese dia.
        jornada = Jornada(
            vigencias_de(profile_user.id if profile_user is not None else None, profile),
            from_date - timedelta(days=contexto_dias + 46), to_date + timedelta(days=contexto_dias + 1),
            festivos, current_tz,
        )

        # Con un turno elegido, lo hecho fuera de turno cuenta en el turno mas
        # cercano (asi los turnos suman lo mismo que todos juntos).
        def del_turno(momento):
            if turno_sel is None:
                return True
            tramo = jornada.tramo_cercano(momento)
            return tramo is not None and tramo.turno.indice == turno_sel.indice

        # Sin turno elegido, cada dia es el del calendario, de 00:00 a 24:00.
        # Con un turno, cada turno entero cuenta el dia en que acaba: la noche
        # del lunes al martes es el martes.
        def dia_de(momento):
            if turno_sel is not None:
                tramo = jornada.tramo_cercano(momento)
                if tramo is not None:
                    return tramo.dia_fin
            return timezone.localtime(momento, current_tz).date()

        def en_rango(momento):
            """Hecho en un dia del rango (y en el turno elegido)."""
            return momento is not None and from_date <= dia_de(momento) <= to_date and del_turno(momento)

        def dia_iso(momento):
            return dia_de(momento).isoformat()

        # Build a tz-aware range for filtering done_at (local midnights)
        from_dt = timezone.make_aware(
            timezone.datetime.combine(from_date, timezone.datetime.min.time()),
            current_tz,
        )
        to_dt_exclusive = timezone.make_aware(
            timezone.datetime.combine(to_date + timedelta(days=1), timezone.datetime.min.time()),
            current_tz,
        )

        # Source of truth: modules whose completado_at falls in the range.
        # This covers both flows: modules finished via mesa queues and
        # modules marked completed from the admin detail (which may or
        # may not have MesaQueueItem rows attached).
        modulos_qs = (
            Modulo.objects
            .select_related('proyecto', 'grupo_bastidor', 'grupo_bastidor__dividido_de')
            .prefetch_related('detalles_fase')
            .filter(completado_at__isnull=False,
                    completado_at__gte=from_dt - timedelta(days=1 if turno_sel else 0),
                    completado_at__lt=to_dt_exclusive + timedelta(days=1 if turno_sel else 0))
        )
        if alcance_ids is not None:
            modulos_qs = modulos_qs.filter(proyecto_id__in=alcance_ids)
        if ferralla_vista is not None:
            modulos_qs = modulos_qs.filter(proyecto__usuario=ferralla_vista, proyecto__fantasma=False)

        modulos_list = [m for m in modulos_qs if en_rango(m.completado_at)]
        modulos_completados = len(modulos_list)

        # Dificultad normalization: mean -> 100 so every UI surface
        # speaks the same language ("relative to the average module").
        fallback = []
        for m in modulos_list:
            fallback.extend(m.detalles_fase.all())
        dificultad_scale = _compute_dificultad_scale(
            ferralla_vista or request.user, fallback_detalles=fallback, proyecto_id=proyecto_id
        )

        # Build a lookup of MesaQueueItem HECHO for the same (modulo, fase)
        # so we can attribute phases to their mesa when available, and a
        # fallback map from modulo id -> GrupoMesas id so we can guess the
        # right mesa for phases that never went through a queue.
        modulo_ids = [m.id for m in modulos_list]
        item_by_modulo_fase = {}
        grupo_mesas_by_modulo = {}
        if modulo_ids:
            mesa_items_qs = (
                MesaQueueItem.objects
                .select_related('mesa')
                .filter(modulo_id__in=modulo_ids, status=MesaQueueStatus.HECHO)
            )
            for it in mesa_items_qs:
                item_by_modulo_fase[(it.modulo_id, it.fase)] = it
                if it.mesa and it.mesa.grupo_id:
                    grupo_mesas_by_modulo.setdefault(it.modulo_id, it.mesa.grupo_id)

        # For modulos that never went through a mesa queue (seeded demo
        # data, admin-only completions, or projects already drained
        # from the cola) we still want them on a mesa row. Try several
        # sources in order: the project's current cola, any bastidor
        # already reserved to a grupo, and finally any grupo owned by
        # the project's user.
        proyecto_ids_in_scope = {m.proyecto_id for m in modulos_list}
        proyecto_to_grupo: dict = {}
        if proyecto_ids_in_scope:
            cola_qs = GrupoMesasProyecto.objects.filter(
                proyecto_id__in=proyecto_ids_in_scope,
            ).order_by('proyecto_id', 'orden', 'id')
            for entry in cola_qs:
                proyecto_to_grupo.setdefault(entry.proyecto_id, entry.grupo_mesas_id)

        # Bastidor reservation falls back second — once a bastidor is
        # stamped with asignado_a, it keeps pointing at its owner grupo
        # even after the project has drained from that grupo's cola.
        reservation_by_modulo: dict = {}
        if proyecto_ids_in_scope:
            bastidor_rows = Modulo.objects.filter(
                id__in=[m.id for m in modulos_list],
                grupo_bastidor__asignado_a__isnull=False,
            ).values_list('id', 'grupo_bastidor__asignado_a_id')
            for modulo_id, grupo_id in bastidor_rows:
                reservation_by_modulo[modulo_id] = grupo_id

        # Last resort: first grupo operativo of the project's user.
        proyecto_usuario_map = {
            p.id: p.usuario_id
            for p in Proyecto.objects.filter(id__in=proyecto_ids_in_scope)
        }
        usuario_to_first_grupo: dict = {}
        usuarios_needed = {uid for uid in proyecto_usuario_map.values() if uid}
        if usuarios_needed:
            for grupo in GrupoMesas.objects.filter(
                usuario_id__in=usuarios_needed
            ).order_by('usuario_id', 'nombre'):
                usuario_to_first_grupo.setdefault(grupo.usuario_id, grupo.id)

        for m in modulos_list:
            if m.id in grupo_mesas_by_modulo:
                continue
            grupo = proyecto_to_grupo.get(m.proyecto_id)
            if grupo is None:
                grupo = reservation_by_modulo.get(m.id)
            if grupo is None:
                usuario_id = proyecto_usuario_map.get(m.proyecto_id)
                if usuario_id is not None:
                    grupo = usuario_to_first_grupo.get(usuario_id)
            if grupo is not None:
                grupo_mesas_by_modulo[m.id] = grupo

        # Cache: GrupoMesas id -> {'INFERIOR': [Mesa por indice], 'SUPERIOR': [...]}
        # so we can attribute orphan phases to the right mesa in the same group.
        grupo_mesas_by_tipo: dict = {}
        grupo_ids_needed = set(grupo_mesas_by_modulo.values())
        if grupo_ids_needed:
            for mesa in Mesa.objects.filter(grupo_id__in=grupo_ids_needed).order_by('indice'):
                bucket = grupo_mesas_by_tipo.setdefault(
                    mesa.grupo_id, {'INFERIOR': [], 'SUPERIOR': [], 'LEGACY': []},
                )
                bucket.setdefault(mesa.tipo, []).append(mesa)

        def _fallback_mesa_for_fase(fase, modulo, grupo_id):
            """Mesa probable para atribuir una fase completada manualmente.

            SUPERIOR -> la primera SUP del grupo (round-robin no aplica
            porque no hay forma de saber a posteriori cual cogio la cola).
            INFERIOR -> distribuye ciclicamente entre las N inferiores
            siguiendo el indice del grupo_bastidor (espejo del planner).
            """
            buckets = grupo_mesas_by_tipo.get(grupo_id, {})
            if fase == 'SUPERIOR':
                sups = buckets.get('SUPERIOR') or []
                return sups[0] if sups else None
            infs = buckets.get('INFERIOR') or []
            if not infs:
                return None
            gb = getattr(modulo, 'grupo_bastidor', None)
            if gb is None:
                return infs[0]
            return infs[(gb.indice - 1) % len(infs)]

        def empty_totals():
            return {
                'fases_completadas': 0,
                # Peso real de lo fabricado: malla recortada mas refuerzos,
                # zunchos, separadores y punzonamientos.
                'peso_total_kg': 0.0,
                'peso_malla_inicial_kg': 0.0,
                'peso_malla_final_kg': 0.0,
                'desperdicio_kg': 0.0,
                'cantidad_cortes': 0,
                'cantidad_refuerzos': 0,
                'cantidad_zunchos': 0,
                'cantidad_separadores': 0,
                'cantidad_punzos': 0,
                'dificultad_total': 0.0,
            }

        def add_detalle(target, detalle):
            target['fases_completadas'] += 1
            if detalle is None:
                return
            if detalle.peso_malla_inicial_kg is not None:
                target['peso_malla_inicial_kg'] += float(detalle.peso_malla_inicial_kg)
            if detalle.peso_malla_final_kg is not None:
                target['peso_malla_final_kg'] += float(detalle.peso_malla_final_kg)
            if detalle.peso_malla_manual_kg is not None:
                # La malla hecha a mano tambien es mallazo del modulo.
                target['peso_malla_final_kg'] += float(detalle.peso_malla_manual_kg)
            if detalle.peso_total_kg is not None:
                target['peso_total_kg'] += float(detalle.peso_total_kg)
            if detalle.desperdicio_kg is not None:
                target['desperdicio_kg'] += float(detalle.desperdicio_kg)
            target['cantidad_cortes'] += detalle.cantidad_cortes or 0
            target['cantidad_refuerzos'] += detalle.cantidad_refuerzos or 0
            target['cantidad_zunchos'] += detalle.cantidad_zunchos or 0
            target['cantidad_separadores'] += detalle.cantidad_separadores or 0
            target['cantidad_punzos'] += detalle.cantidad_punzos or 0
            target['dificultad_total'] += _compute_dificultad(detalle) * dificultad_scale

        totals = empty_totals()
        por_mesa = {}
        por_dia = {}
        por_hora = {}
        single_day = from_date == to_date

        # Each completed module contributes its INF + SUP phases to the
        # aggregated stats. For per-mesa break-down we look up the
        # matching MesaQueueItem; if not present, phases are attributed
        # to a synthetic "Manual" bucket (no mesa id).
        for modulo in modulos_list:
            local_dt = timezone.localtime(modulo.completado_at, current_tz)
            dia_key = dia_iso(modulo.completado_at)
            if dia_key not in por_dia:
                por_dia[dia_key] = {'fecha': dia_key, 'modulos_completados': 0, **empty_totals()}
            por_dia[dia_key]['modulos_completados'] += 1

            if single_day:
                hora_key = f'{local_dt.hour:02d}'
                if hora_key not in por_hora:
                    por_hora[hora_key] = {'hora': hora_key, 'modulos_completados': 0, **empty_totals()}
                por_hora[hora_key]['modulos_completados'] += 1

            for detalle in modulo.detalles_fase.all():
                add_detalle(totals, detalle)
                add_detalle(por_dia[dia_key], detalle)
                if single_day:
                    add_detalle(por_hora[hora_key], detalle)

                it = item_by_modulo_fase.get((modulo.id, detalle.fase))
                if it is not None:
                    mesa_key = it.mesa_id
                    if mesa_key not in por_mesa:
                        por_mesa[mesa_key] = {
                            'mesa_id': mesa_key,
                            'mesa_nombre': it.mesa.nombre,
                            'tipo': it.mesa.tipo,
                            'indice': it.mesa.indice,
                            **empty_totals(),
                        }
                    add_detalle(por_mesa[mesa_key], detalle)
                    continue

                # Fallback: pick the mesa from the same group that the
                # planner would have targeted for this fase. Keeps
                # 'manual' completions visible on a real mesa instead of
                # falling into a "Sin mesa asignada" bucket.
                fallback_mesa = _fallback_mesa_for_fase(
                    detalle.fase, modulo, grupo_mesas_by_modulo.get(modulo.id),
                )
                if fallback_mesa is not None:
                    mesa_key = fallback_mesa.id
                    if mesa_key not in por_mesa:
                        por_mesa[mesa_key] = {
                            'mesa_id': mesa_key,
                            'mesa_nombre': fallback_mesa.nombre,
                            'tipo': fallback_mesa.tipo,
                            'indice': fallback_mesa.indice,
                            **empty_totals(),
                        }
                    add_detalle(por_mesa[mesa_key], detalle)
                else:
                    manual_key = f'sin-mesa-{detalle.fase}'
                    if manual_key not in por_mesa:
                        por_mesa[manual_key] = {
                            'mesa_id': None,
                            'mesa_nombre': f'Sin mesa asignada ({detalle.fase})',
                            'tipo': 'LEGACY',
                            'indice': 0,
                            **empty_totals(),
                        }
                    add_detalle(por_mesa[manual_key], detalle)

        # Required output comes from current project deadlines.
        # Los fantasmas no son trabajo de la ferralla: fuera tambien para Moden.
        planning_projects = Proyecto.objects.filter(fantasma=False)
        if alcance_ids is not None:
            planning_projects = planning_projects.filter(pk__in=alcance_ids)
        if ferralla_vista is not None:
            planning_projects = planning_projects.filter(usuario=ferralla_vista)
        planning = demand_summary(annotated_projects(planning_projects))
        # El objetivo es lo que tiene que sacar la ferralla con todo su trabajo:
        # mirar un proyecto o un edificio no cambia los modulos que necesita al dia.
        target_projects = planning_projects
        if alcance_ids is not None:
            target_projects = Proyecto.objects.filter(
                Q(usuario_id__in=planning_projects.filter(usuario__isnull=False).values('usuario_id'))
                | Q(pk__in=planning_projects.filter(usuario__isnull=True).values('pk'))
            )
        festivos_rango = sorted(dia for dia in festivos if from_date <= dia <= to_date)
        ahora = timezone.now()
        # Horas de turno dentro de cada dia del rango: un turno de noche reparte
        # sus horas entre los dos dias. 'turnos' es la parte de turno de cada
        # dia (la madrugada y la noche de un dia suman uno).
        dias_rango = {}
        ventanas_dia = {}
        # Las mismas ventanas con las personas de su turno: horas-hombre trabajadas.
        ventanas_personas_dia = {}
        horas_dia = set()
        eje_dia = []
        working_seconds = 0.0
        # Segundos trabajados por las personas de cada turno (fijas).
        working_person_seconds = 0.0
        # Lo mismo por dia: con un proyecto o edificio elegido, cada dia cuenta su parte.
        segundos_turno_dia = {}
        segundos_persona_dia = {}
        # Con un turno elegido, lo trabajado fuera de turno se atribuye al tramo
        # mas cercano (como los modulos): cada hueco entre turnos se reparte a
        # medias entre el que acaba de terminar y el que va a empezar (en tiempo
        # real, no de reloj: el cambio de hora no mueve la mitad).
        atribucion_dia = {}
        atribucion_tramo = {}
        if turno_sel is not None:
            from datetime import timezone as _dt_tz
            from api.actividad import union as _union

            def _mitad(a, b):
                a, b = a.astimezone(_dt_tz.utc), b.astimezone(_dt_tz.utc)
                return a + (b - a) / 2

            bloques = _union([(t.inicio, t.fin) for t in jornada.tramos])
            for indice_bloque, (bloque_inicio, bloque_fin) in enumerate(bloques):
                antes = bloques[indice_bloque - 1][1] if indice_bloque > 0 else None
                despues = bloques[indice_bloque + 1][0] if indice_bloque + 1 < len(bloques) else None
                del_bloque = [t for t in jornada.tramos if t.inicio >= bloque_inicio and t.fin <= bloque_fin]
                primero = min(del_bloque, key=lambda t: t.inicio)
                ultimo = max(del_bloque, key=lambda t: t.fin)
                for t in del_bloque:
                    atribucion_tramo[id(t)] = (
                        _mitad(antes, bloque_inicio) if t is primero and antes is not None else t.inicio,
                        _mitad(bloque_fin, despues) if t is ultimo and despues is not None else t.fin,
                    )
        for tramo in jornada.tramos:
            if turno_sel is None or tramo.turno.indice != turno_sel.indice or not (from_date <= tramo.dia_fin <= to_date):
                continue
            atribucion_dia.setdefault(tramo.dia_fin.isoformat(), []).append(atribucion_tramo[id(tramo)])
            # Un turno elegido: entero, en el dia en que acaba.
            dia = dias_rango.setdefault(tramo.dia_fin.isoformat(), {'fecha': tramo.dia_fin.isoformat(), 'turnos': 0.0, 'horas': 0.0})
            dia['turnos'] += 1
            dia['horas'] += tramo.segundos / 3600.0
            if tramo.inicio < ahora:
                # Solo lo que ya ha pasado: lo que queda de turno no es tiempo muerto.
                ventanas_dia.setdefault(tramo.dia_fin.isoformat(), []).append((tramo.inicio, min(tramo.fin, ahora)))
                ventanas_personas_dia.setdefault(tramo.dia_fin.isoformat(), []).append(
                    (tramo.inicio, min(tramo.fin, ahora), tramo.turno.personas))
                trabajado = (min(tramo.fin, ahora) - tramo.inicio).total_seconds()
                working_seconds += trabajado
                working_person_seconds += trabajado * tramo.turno.personas
                clave_dia = tramo.dia_fin.isoformat()
                segundos_turno_dia[clave_dia] = segundos_turno_dia.get(clave_dia, 0.0) + trabajado
                segundos_persona_dia[clave_dia] = (
                    segundos_persona_dia.get(clave_dia, 0.0) + trabajado * tramo.turno.personas
                )
            if single_day:
                # La grafica, de una hora antes a la hora en que acaba.
                hora = timezone.localtime(tramo.inicio, current_tz).replace(minute=0, second=0, microsecond=0)
                for etiqueta_hora in range(int((tramo.fin - hora).total_seconds() // 3600)):
                    horas_dia.add(f'{timezone.localtime(hora + timedelta(hours=etiqueta_hora), current_tz).hour:02d}')
                momento = hora - timedelta(hours=1)
                while momento <= tramo.fin:
                    local = timezone.localtime(momento, current_tz)
                    eje_dia.append({'hora': f'{local.hour:02d}', 'inicio': local.isoformat()})
                    momento += timedelta(hours=1)
        for tramo in jornada.tramos:
            if turno_sel is not None:
                break
            cursor = max(tramo.inicio, from_dt)
            final = min(tramo.fin, to_dt_exclusive)
            while cursor < final:
                fecha = timezone.localtime(cursor, current_tz).date()
                medianoche = timezone.make_aware(
                    timezone.datetime.combine(fecha + timedelta(days=1), timezone.datetime.min.time()), current_tz,
                )
                corte = min(final, medianoche)
                segundos = (corte - cursor).total_seconds()
                dia = dias_rango.setdefault(fecha.isoformat(), {'fecha': fecha.isoformat(), 'turnos': 0.0, 'horas': 0.0})
                dia['turnos'] += segundos / tramo.segundos
                dia['horas'] += segundos / 3600.0
                # Horas ya trabajadas: un turno en curso cuenta hasta ahora, y
                # solo esa parte puede tener tiempo muerto.
                if cursor < ahora:
                    ventanas_dia.setdefault(fecha.isoformat(), []).append((cursor, min(corte, ahora)))
                    ventanas_personas_dia.setdefault(fecha.isoformat(), []).append(
                        (cursor, min(corte, ahora), tramo.turno.personas))
                    trabajado = (min(corte, ahora) - cursor).total_seconds()
                    working_seconds += trabajado
                    working_person_seconds += trabajado * tramo.turno.personas
                    clave_dia = fecha.isoformat()
                    segundos_turno_dia[clave_dia] = segundos_turno_dia.get(clave_dia, 0.0) + trabajado
                    segundos_persona_dia[clave_dia] = (
                        segundos_persona_dia.get(clave_dia, 0.0) + trabajado * tramo.turno.personas
                    )
                if single_day:
                    hora = timezone.localtime(cursor, current_tz).replace(minute=0, second=0, microsecond=0)
                    while hora < corte:
                        horas_dia.add(f'{hora.hour:02d}')
                        hora = timezone.localtime(hora + timedelta(hours=1), current_tz)
                cursor = corte
        # Objetivo de cada dia laborable del rango: el ritmo de su tramo.
        # Con un turno elegido, la noche que acaba el primer dia empieza la
        # vispera: el objetivo se calcula desde un dia antes.
        esperado = _objetivo_del_turno(
            period_target_summary(target_projects, from_date - timedelta(days=1 if turno_sel else 0), to_date),
            jornada, from_date, to_date, turno_sel,
        )
        for fecha, objetivo in esperado.get('por_dia', {}).items():
            dias_rango.setdefault(fecha, {'fecha': fecha, 'turnos': 0.0, 'horas': 0.0})['objetivo'] = objetivo
        for dia in dias_rango.values():
            dia['turnos'] = round(dia['turnos'], 2)
            dia['horas'] = round(dia['horas'], 2)
            dia.setdefault('objetivo', 0.0)
        working_days = len(dias_rango)

        # Con un proyecto o edificio elegido, de cada dia solo cuenta la parte
        # dedicada a lo elegido: sus paneles hechos ese dia entre todos los de
        # la ferralla. Asi los dias en que se fabrico otra cosa (o nada) no
        # diluyen sus horas ni sus ritmos. Sin eleccion, None: todo entero.
        parte_dia = None
        parte_mesa = None
        if alcance_ids is not None:
            alcance = set(alcance_ids)
            paneles_qs = MesaQueueItem.objects.filter(
                status=MesaQueueStatus.HECHO, done_at__isnull=False, mesa__isnull=False,
                done_at__gte=from_dt - timedelta(days=1), done_at__lt=to_dt_exclusive + timedelta(days=1),
            )
            if ferralla_vista is not None:
                paneles_qs = paneles_qs.filter(mesa__usuario=ferralla_vista)
            elif profile_user is not None:
                paneles_qs = paneles_qs.filter(mesa__usuario=profile_user)
            todos_dia, suyos_dia, todos_mesa, suyos_mesa = {}, {}, {}, {}
            for hecho_at, proyecto_panel, mesa_panel in paneles_qs.values_list(
                'done_at', 'modulo__proyecto_id', 'mesa_id',
            ):
                if not en_rango(hecho_at):
                    continue
                fecha_panel = dia_iso(hecho_at)
                todos_dia[fecha_panel] = todos_dia.get(fecha_panel, 0) + 1
                todos_mesa[mesa_panel] = todos_mesa.get(mesa_panel, 0) + 1
                if proyecto_panel in alcance:
                    suyos_dia[fecha_panel] = suyos_dia.get(fecha_panel, 0) + 1
                    suyos_mesa[mesa_panel] = suyos_mesa.get(mesa_panel, 0) + 1
            parte_dia = {}
            for fecha_panel in set(todos_dia) | set(por_dia):
                suyos = suyos_dia.get(fecha_panel, 0)
                todos = todos_dia.get(fecha_panel, 0)
                if not suyos:
                    # Modulos terminados sin pasar por las mesas: dos paneles cada uno
                    # (sin ningun panel de la ferralla ese dia, el dia entero).
                    suyos = 2 * por_dia.get(fecha_panel, {}).get('modulos_completados', 0)
                    todos += suyos
                if suyos:
                    parte_dia[fecha_panel] = suyos / todos
            parte_mesa = {mesa: suyos_mesa.get(mesa, 0) / n for mesa, n in todos_mesa.items() if n}
            # Las horas de turno, solo la parte de cada dia.
            working_seconds = sum(s * parte_dia.get(f, 0.0) for f, s in segundos_turno_dia.items())
            working_person_seconds = sum(s * parte_dia.get(f, 0.0) for f, s in segundos_persona_dia.items())

        def parte(fecha):
            """La parte del dia que cuenta: entera si no hay nada elegido."""
            return 1.0 if parte_dia is None else parte_dia.get(fecha, 0.0)

        if parte_dia is not None:
            totals['dias_dedicados'] = round(sum(
                valor for fecha, valor in parte_dia.items()
                if from_date.isoformat() <= fecha <= to_date.isoformat()
            ), 2)
        working_hours = working_seconds / 3600.0
        # Sin turno, en orden de reloj; con un turno, en el orden del turno.
        horas_dia = [item['hora'] for item in eje_dia if item['hora'] in horas_dia] if eje_dia else sorted(horas_dia)
        totals['horas_productivas'] = round(working_hours, 2)
        totals['modulos_por_hora'] = round(
            modulos_completados / working_hours, 2
        ) if working_hours > 0 else 0.0
        totals['kg_por_hora'] = round(
            totals['peso_total_kg'] / working_hours, 2
        ) if working_hours > 0 else 0.0
        # Kilos por hora-hombre: las horas de cada turno por sus personas
        # (fijas, las pone la ferralla). Sin personas no hay cifra.
        horas_hombre = working_person_seconds / 3600.0
        totals['horas_hombre'] = round(horas_hombre, 2)
        totals['kg_por_hora_hombre'] = round(
            totals['peso_total_kg'] / horas_hombre, 2
        ) if horas_hombre > 0 else None

        # Trabajo + tiempo muerto, deducidos de las senales de las mesas. Solo
        # con una ferralla delante: el admin mirando todas no tiene turno que medir.
        from api.actividad import Actividad, CRITERIO, horas as _h, solape as _solape
        actividad = None
        muerto_por_causa = None
        actividad_dia = {}
        mesas_actividad = (
            list(Mesa.objects.filter(usuario=profile_user).order_by('indice', 'id')) if profile_user is not None else []
        )
        if profile_user is not None:
            actividad = Actividad(
                mesas_actividad, from_dt - timedelta(days=2), to_dt_exclusive + timedelta(days=2), current_tz,
            )
            causas = {'sin_registro': 0.0, 'empezo_tarde': 0.0, 'acabo_pronto': 0.0, 'paradas': 0.0}
            trabajo_total = muerto_total = fuera_total = 0.0
            # Horas-hombre de verdad: lo trabajado en cada turno por sus personas
            # (y lo de fuera de turno aparte: cuenta en las dos cifras).
            trabajo_hombre_total = fuera_hombre_total = 0.0
            # Todos los dias del rango: un sabado trabajado sin turno tambien
            # cuenta (como trabajo fuera de turno). Con un turno elegido, sus dias.
            if turno_sel is None:
                fechas = [(from_date + timedelta(days=i)).isoformat() for i in range((to_date - from_date).days + 1)]
            else:
                fechas = list(dias_rango)
            for fecha in fechas:
                ventanas = ventanas_dia.get(fecha, [])
                desglose = actividad.desglose(ventanas)
                if turno_sel is None:
                    dia_inicio = timezone.make_aware(timezone.datetime.combine(
                        timezone.datetime.fromisoformat(fecha).date(), timezone.datetime.min.time()), current_tz)
                    dia_entero = [(dia_inicio, dia_inicio + timedelta(days=1))]
                    fuera = actividad.trabajo_fuera(ventanas, *dia_entero[0])
                else:
                    # Lo trabajado fuera de turno que toca a este tramo (hasta ahora).
                    dia_entero = [(a, min(b, ahora)) for a, b in atribucion_dia.get(fecha, []) if a < ahora]
                    fuera = sum(actividad.trabajo_fuera(ventanas, a, b) for a, b in dia_entero)
                if fecha not in dias_rango and fuera == 0:
                    # Ni turno ni trabajo: el dia no sale.
                    continue
                parte_del_dia = parte(fecha)
                if parte_del_dia <= 0:
                    # Con algo elegido, un dia sin nada suyo ni cuenta ni sale.
                    continue
                if parte_del_dia < 1:
                    desglose = {
                        clave: valor * parte_del_dia if clave not in ('abre', 'cierra') else valor
                        for clave, valor in desglose.items()
                    }
                    fuera *= parte_del_dia
                for causa in causas:
                    causas[causa] += desglose[causa]
                trabajo_total += desglose['trabajo'] + fuera
                con_personas = ventanas_personas_dia.get(fecha, [])
                trabajo_hombre_total += parte_del_dia * sum(
                    actividad.trabajo_en(a, b) * personas for a, b, personas in con_personas
                )
                if fuera:
                    # Lo trabajado fuera de turno, con las personas del turno del dia
                    # o, sin turno ese dia, las del turno mas cercano.
                    if con_personas:
                        personas_fuera = con_personas[0][2]
                    else:
                        cercano = jornada.tramo_cercano(timezone.make_aware(timezone.datetime.combine(
                            timezone.datetime.fromisoformat(fecha).date(), timezone.datetime.min.time()), current_tz,
                        ) + timedelta(hours=12))
                        personas_fuera = cercano.turno.personas if cercano is not None else 0
                    fuera_hombre_total += fuera * personas_fuera
                muerto_total += desglose['muerto']
                fuera_total += fuera
                actividad_dia[fecha] = {
                    'horas_turno': _h(desglose['turno']),
                    'horas_trabajo': _h(desglose['trabajo'] + fuera),
                    'horas_muertas': _h(desglose['muerto']),
                    'horas_fuera_turno': _h(fuera),
                    'sin_registro': bool(ventanas) and desglose['trabajo'] == 0 and desglose['sin_registro'] > 0,
                    # Estimado si parte del trabajo del dia viene de una mesa sin eventos.
                    'estimado': actividad.estimado_en(dia_entero),
                    'abre': timezone.localtime(desglose['abre'], current_tz).isoformat() if desglose['abre'] else None,
                    'cierra': timezone.localtime(desglose['cierra'], current_tz).isoformat() if desglose['cierra'] else None,
                    'causas': {causa: _h(desglose[causa]) for causa in causas},
                }
            totals['horas_trabajo'] = _h(trabajo_total)
            totals['horas_muertas'] = _h(muerto_total)
            totals['horas_fuera_turno'] = _h(fuera_total)
            totals['modulos_por_hora_trabajo'] = (
                round(modulos_completados / (trabajo_total / 3600.0), 2) if trabajo_total > 0 else 0.0
            )
            # Kilos por hora-hombre trabajada (sin el tiempo muerto) y con todas
            # las horas: las de turno, muertas incluidas, y lo trabajado fuera.
            hombre_trabajo = trabajo_hombre_total + fuera_hombre_total
            hombre_todas = working_person_seconds + fuera_hombre_total
            totals['horas_hombre_trabajo'] = _h(hombre_trabajo)
            totals['kg_por_hora_hombre_trabajo'] = (
                round(totals['peso_total_kg'] / (hombre_trabajo / 3600.0), 2) if hombre_trabajo > 0 else None
            )
            totals['horas_hombre'] = _h(hombre_todas)
            totals['kg_por_hora_hombre'] = (
                round(totals['peso_total_kg'] / (hombre_todas / 3600.0), 2) if hombre_todas > 0 else None
            )
            totals['kg_por_hora_trabajo'] = (
                round(totals['peso_total_kg'] / (trabajo_total / 3600.0), 2) if trabajo_total > 0 else 0.0
            )
            muerto_por_causa = {causa: _h(valor) for causa, valor in causas.items()}
        # Por hora, en la vista de un dia: minutos de trabajo y muertos.
        actividad_hora = {}
        if single_day and actividad is not None:
            if eje_dia:
                horas_eje = [(item['hora'], timezone.datetime.fromisoformat(item['inicio'])) for item in eje_dia]
            else:
                base = from_dt
                horas_eje = [(f'{h:02d}', base + timedelta(hours=h)) for h in range(24)]
            ventanas_todas = [v for lista in ventanas_dia.values() for v in lista]
            # Con algo elegido, cada hora cuenta la parte del dia dedicada a ello.
            parte_hora = parte(from_date.isoformat())
            for etiqueta, inicio_hora in horas_eje:
                fin_hora = inicio_hora + timedelta(hours=1)
                turno_h = _solape(ventanas_todas, inicio_hora, fin_hora)
                trabajo_h = _solape(actividad.fabrica, inicio_hora, fin_hora)
                # Muerto = turno de esa hora menos lo trabajado dentro del turno.
                trabajo_en_turno_h = sum(
                    _solape(actividad.fabrica, max(a, inicio_hora), min(b, fin_hora))
                    for a, b in ventanas_todas if b > inicio_hora and a < fin_hora
                )
                # Las horas sin turno ni trabajo no salen en la grafica.
                if not turno_h and not trabajo_h:
                    continue
                if parte_hora <= 0:
                    continue
                turno_h *= parte_hora
                trabajo_h *= parte_hora
                trabajo_en_turno_h *= parte_hora
                actividad_hora[etiqueta] = {
                    'minutos_turno': round(turno_h / 60.0, 1),
                    'minutos_trabajo': round(trabajo_h / 60.0, 1),
                    'minutos_muertos': round(max(0.0, turno_h - trabajo_en_turno_h) / 60.0, 1),
                    'estimado': actividad.estimado_en([(inicio_hora, fin_hora)]),
                }

        # Tiempo por panel. La ventana es mas ancha que el rango: da contexto a
        # las graficas (periodo anterior y siguiente) y el panel anterior de
        # cada mesa para la aproximacion.
        import statistics
        ventana_desde = from_dt - timedelta(days=contexto_dias)
        ventana_hasta = to_dt_exclusive + timedelta(days=contexto_dias)
        fechas_fases = [it.done_at for it in item_by_modulo_fase.values() if it.done_at is not None]
        if fechas_fases:
            primera = timezone.localtime(min(fechas_fases), current_tz).replace(
                hour=0, minute=0, second=0, microsecond=0,
            )
            ventana_desde = max(min(ventana_desde, primera), from_dt - timedelta(days=45))
        tiempo_items_qs = (
            MesaQueueItem.objects.select_related('mesa', 'modulo')
            .filter(status=MesaQueueStatus.HECHO, done_at__gte=ventana_desde, done_at__lt=ventana_hasta)
            .exclude(mesa__isnull=True)
        )
        if ferralla_vista is not None:
            tiempo_items_qs = tiempo_items_qs.filter(mesa__usuario=ferralla_vista)
        elif profile_user is not None:
            tiempo_items_qs = tiempo_items_qs.filter(mesa__usuario=profile_user)
        ventana_items = list(tiempo_items_qs)
        tiempos_por_item = _tiempos_fabricacion(ventana_items, jornada)
        proyecto_filtro = set(alcance_ids) if alcance_ids is not None else None

        def _mediana(valores):
            return round(statistics.median(valores), 1) if valores else None

        def _tiempos_bucket(bucket, fases):
            fases = fases or {}
            bucket['tiempo_inferior_min'] = _mediana(fases.get('INFERIOR', []))
            bucket['tiempo_superior_min'] = _mediana(fases.get('SUPERIOR', []))
            bucket['tiempo_inferior_paneles'] = len(fases.get('INFERIOR', []))
            bucket['tiempo_superior_paneles'] = len(fases.get('SUPERIOR', []))

        tiempos_fase = {'INFERIOR': [], 'SUPERIOR': []}
        tiempos_mesa = {}
        tiempos_dia = {}
        tiempos_hora = {}
        for it in ventana_items:
            valor = tiempos_por_item.get(it.id)
            if valor is None:
                continue
            if proyecto_filtro is not None and it.modulo.proyecto_id not in proyecto_filtro:
                continue
            if not del_turno(it.done_at):
                continue
            local_done = timezone.localtime(it.done_at, current_tz)
            tiempos_dia.setdefault(dia_iso(it.done_at), {}).setdefault(it.fase, []).append(valor[0])
            if not en_rango(it.done_at):
                continue
            tiempos_fase.setdefault(it.fase, []).append(valor)
            tiempos_mesa.setdefault(it.mesa_id, {'mesa': it.mesa, 'valores': []})['valores'].append(valor)
            if single_day:
                tiempos_hora.setdefault(f'{local_done.hour:02d}', {}).setdefault(it.fase, []).append(valor[0])

        for mesa_id, data in tiempos_mesa.items():
            if mesa_id not in por_mesa:
                por_mesa[mesa_id] = {
                    'mesa_id': mesa_id,
                    'mesa_nombre': data['mesa'].nombre,
                    'tipo': data['mesa'].tipo,
                    'indice': data['mesa'].indice,
                    **empty_totals(),
                }
        for mesa in mesas_actividad:
            # Las mesas apagadas no salen con el turno entero muerto; con algo
            # elegido, tampoco las que no hicieron nada suyo.
            if parte_mesa is not None and not parte_mesa.get(mesa.id):
                continue
            if mesa.activa and mesa.id not in por_mesa and ventanas_dia:
                por_mesa[mesa.id] = {
                    'mesa_id': mesa.id, 'mesa_nombre': mesa.nombre, 'tipo': mesa.tipo, 'indice': mesa.indice,
                    **empty_totals(),
                }
        ventanas_periodo = [v for lista in ventanas_dia.values() for v in lista]
        for mesa_id, bucket in por_mesa.items():
            resumen = _resumen_tiempos(tiempos_mesa.get(mesa_id, {}).get('valores', []))
            bucket['tiempo_mediana_min'] = resumen['mediana_min']
            bucket['tiempo_paneles'] = resumen['paneles']
            bucket['tiempo_medidos'] = resumen['medidos']
            if isinstance(mesa_id, int) and actividad is not None:
                desglose_mesa = actividad.mesa_desglose(mesa_id, ventanas_periodo)
                if parte_mesa is not None:
                    # Solo la parte de la mesa dedicada a lo elegido (sus paneles
                    # entre todos los que hizo en el periodo).
                    parte_de_la_mesa = parte_mesa.get(mesa_id, 0.0)
                    desglose_mesa = {
                        **desglose_mesa,
                        'trabajo': desglose_mesa['trabajo'] * parte_de_la_mesa,
                        'muerto': desglose_mesa['muerto'] * parte_de_la_mesa,
                    }
                bucket['horas_trabajo'] = _h(desglose_mesa['trabajo'])
                bucket['horas_muertas'] = _h(desglose_mesa['muerto'])
                bucket['paradas'] = desglose_mesa['paradas']
                bucket['estimado'] = desglose_mesa['estimado']
                # Por panel hecho en la mesa en el periodo, no por modulo terminado.
                bucket['min_trabajo_por_panel'] = (
                    round(desglose_mesa['trabajo'] / 60.0 / resumen['paneles'], 1)
                    if resumen['paneles'] and desglose_mesa['trabajo'] else None
                )

        # Tiempo por dia (y por hora en la vista de un dia), tambien en los dias
        # con paneles hechos pero sin modulos terminados.
        from_iso, to_iso = from_date.isoformat(), to_date.isoformat()
        for fecha in list(tiempos_dia) + list(actividad_dia):
            if from_iso <= fecha <= to_iso and fecha not in por_dia:
                por_dia[fecha] = {'fecha': fecha, 'modulos_completados': 0, **empty_totals()}
        for fecha, bucket in por_dia.items():
            _tiempos_bucket(bucket, tiempos_dia.get(fecha))
            bucket.update(actividad_dia.get(fecha, {}))
        if single_day:
            for hora in list(tiempos_hora) + list(actividad_hora):
                if hora not in por_hora:
                    por_hora[hora] = {'hora': hora, 'modulos_completados': 0, **empty_totals()}
            for hora, bucket in por_hora.items():
                _tiempos_bucket(bucket, tiempos_hora.get(hora))
                bucket.update(actividad_hora.get(hora, {}))

        # Contexto: los dias de antes y de despues del rango, para que las
        # graficas prolonguen la linea hacia el periodo vecino.
        contexto_desde = from_dt - timedelta(days=contexto_dias)
        contexto_base = Modulo.objects.prefetch_related('detalles_fase').filter(completado_at__isnull=False)
        if alcance_ids is not None:
            contexto_base = contexto_base.filter(proyecto_id__in=alcance_ids)
        if ferralla_vista is not None:
            contexto_base = contexto_base.filter(proyecto__usuario=ferralla_vista, proyecto__fantasma=False)
        contexto_modulos = [
            modulo for modulo in contexto_base.filter(
                Q(completado_at__gte=contexto_desde - timedelta(days=1), completado_at__lt=from_dt + timedelta(days=1))
                | Q(completado_at__gte=to_dt_exclusive - timedelta(days=1), completado_at__lt=ventana_hasta)
            )
            if not (from_date <= dia_de(modulo.completado_at) <= to_date) and del_turno(modulo.completado_at)
        ]
        contexto_dia = {}
        for modulo in contexto_modulos:
            fecha = dia_iso(modulo.completado_at)
            bucket = contexto_dia.setdefault(
                fecha, {'fecha': fecha, 'modulos_completados': 0, **empty_totals()},
            )
            bucket['modulos_completados'] += 1
            for detalle in modulo.detalles_fase.all():
                add_detalle(bucket, detalle)
        contexto_desde_iso = timezone.localtime(contexto_desde, current_tz).date().isoformat()
        for fecha in tiempos_dia:
            fuera = fecha < from_iso or fecha > to_iso
            if fuera and fecha >= contexto_desde_iso and fecha not in contexto_dia:
                contexto_dia[fecha] = {'fecha': fecha, 'modulos_completados': 0, **empty_totals()}
        for fecha, bucket in contexto_dia.items():
            _tiempos_bucket(bucket, tiempos_dia.get(fecha))
        contexto = {
            'anterior': sorted(
                (b for fecha, b in contexto_dia.items() if fecha < from_iso), key=lambda b: b['fecha'],
            ),
            'siguiente': sorted(
                (b for fecha, b in contexto_dia.items() if fecha > to_iso), key=lambda b: b['fecha'],
            ),
        }

        # Detalle por modulo terminado en el rango: mesa, hora, minutos y kilos
        # de cada fase.
        def _decimal(value):
            return round(float(value), 2) if value is not None else None

        def _fase_detalle(modulo, fase, detalles):
            detalle = detalles.get(fase)
            it = item_by_modulo_fase.get((modulo.id, fase))
            if detalle is None and it is None:
                return None
            valor = tiempos_por_item.get(it.id) if it is not None else None
            return {
                'mesa_nombre': it.mesa.nombre if it is not None and it.mesa is not None else None,
                'done_at': (
                    timezone.localtime(it.done_at, current_tz).isoformat()
                    if it is not None and it.done_at else None
                ),
                'minutos': round(valor[0], 1) if valor else None,
                'medido': bool(valor and valor[1]),
                # Lo que la fase estuvo parada en la mesa (solo si se midio).
                **(valor[2] if valor and valor[2] else {
                    'sin_pulsar_min': None, 'parado_min': None, 'parado_turno_min': None,
                    'parado_fuera_min': None, 'pernocto': None,
                }),
                # peso_kg es el total de la fase; malla_kg, solo la malla recortada.
                'peso_kg': _decimal(detalle.peso_total_kg) if detalle else None,
                'malla_kg': (
                    _decimal((detalle.peso_malla_final_kg or 0) + (detalle.peso_malla_manual_kg or 0))
                    if detalle and (
                        detalle.peso_malla_final_kg is not None or detalle.peso_malla_manual_kg is not None
                    ) else None
                ),
                'desperdicio_kg': _decimal(detalle.desperdicio_kg) if detalle else None,
                'cortes': (detalle.cantidad_cortes or 0) if detalle else 0,
                'refuerzos': (detalle.cantidad_refuerzos or 0) if detalle else 0,
                'dificultad': round(_compute_dificultad(detalle) * dificultad_scale, 1) if detalle else 0.0,
            }

        modulos_detalle = []
        tiempos_modulo = []
        for modulo in modulos_list:
            detalles = {detalle.fase: detalle for detalle in modulo.detalles_fase.all()}
            inferior = _fase_detalle(modulo, 'INFERIOR', detalles)
            superior = _fase_detalle(modulo, 'SUPERIOR', detalles)
            fases = [fase for fase in (inferior, superior) if fase]
            minutos = None
            if (
                inferior and superior
                and inferior['minutos'] is not None and superior['minutos'] is not None
            ):
                minutos = round(inferior['minutos'] + superior['minutos'], 1)
                parado = (
                    {'parado_min': round(inferior['parado_min'] + superior['parado_min'], 1)}
                    if inferior['parado_min'] is not None and superior['parado_min'] is not None else None
                )
                tiempos_modulo.append((minutos, inferior['medido'] and superior['medido'], parado))
            grupo = modulo.grupo_bastidor
            modulos_detalle.append({
                'id': modulo.id,
                'nombre': modulo.nombre,
                'proyecto_id': modulo.proyecto_id,
                'proyecto_nombre': modulo.proyecto.nombre if modulo.proyecto else '',
                'grupo': grupo.etiqueta if grupo is not None else None,
                'completado_at': timezone.localtime(modulo.completado_at, current_tz).isoformat(),
                'turno': (jornada.tramo_de(modulo.completado_at).turno.nombre
                          if jornada.tramo_de(modulo.completado_at) is not None else None),
                'inferior': inferior,
                'superior': superior,
                'minutos': minutos,
                'peso_kg': round(sum(fase['peso_kg'] or 0 for fase in fases), 2),
                'malla_kg': round(sum(fase['malla_kg'] or 0 for fase in fases), 2),
                'desperdicio_kg': round(sum(fase['desperdicio_kg'] or 0 for fase in fases), 2),
                'dificultad': round(sum(fase['dificultad'] for fase in fases), 1),
            })
        modulos_detalle.sort(key=lambda row: row['completado_at'], reverse=True)

        tiempos = {
            'inferior': _resumen_tiempos(tiempos_fase.get('INFERIOR', [])),
            'superior': _resumen_tiempos(tiempos_fase.get('SUPERIOR', [])),
            'modulo': _resumen_tiempos(tiempos_modulo),
        }

        return Response({
            'range': {
                'from': from_date.isoformat(),
                'to': to_date.isoformat(),
                'working_days': working_days,
                # Dias con horas de turno, para repartir el objetivo.
                'dias': sorted(dias_rango.values(), key=lambda dia: dia['fecha']),
                'horas': horas_dia if single_day else None,
                # Con un turno elegido, la vista de un dia es ese turno entero.
                'eje': eje_dia if single_day and eje_dia else None,
                'festivos': [dia.isoformat() for dia in festivos_rango],
            },
            'totals': {
                'modulos_completados': modulos_completados,
                **totals,
            },
            'por_mesa': sorted(
                por_mesa.values(),
                key=lambda x: (x['tipo'], x['indice'], x['mesa_nombre']),
            ),
            'por_dia': sorted(por_dia.values(), key=lambda x: x['fecha']),
            'por_hora': sorted(por_hora.values(), key=lambda x: x['hora']) if single_day else None,
            'esperado': {
                # Ritmo necesario hoy (el tramo en curso del plan).
                'ritmo_necesario': planning['modulos_por_dia'],
                **esperado,
            },
            'planificacion': planning,
            'muerto_por_causa': muerto_por_causa,
            'criterio': CRITERIO,
            'turnos': [{'indice': turno.indice, 'nombre': turno.nombre} for turno in turnos],
            'turno': turno_sel.indice if turno_sel is not None else None,
            'tiempos': tiempos,
            'contexto': contexto,
            'modulos': modulos_detalle,
            'proyecto': (
                {
                    'tipo': 'proyecto',
                    'id': proyecto_filtrado.id,
                    'nombre': proyecto_filtrado.nombre,
                    'modulos_total': proyecto_filtrado.modulos.count(),
                    'modulos_completados': proyecto_filtrado.modulos.filter(completado_at__isnull=False).count(),
                    'fecha_montaje': proyecto_filtrado.fecha_montaje.isoformat() if proyecto_filtrado.fecha_montaje else None,
                } if proyecto_filtrado is not None
                else _resumen_edificio(edificio_filtrado, modulos_detalle) if edificio_filtrado is not None
                else None
            ),
        })


class DetalleModuloFaseViewSet(viewsets.ModelViewSet):
    """
    API endpoint para datos tecnicos importados por modulo y fase.
    """
    queryset = DetalleModuloFase.objects.select_related('modulo', 'modulo__proyecto').all()
    serializer_class = DetalleModuloFaseSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = DetalleModuloFase.objects.select_related('modulo', 'modulo__proyecto').all()
        if not _is_admin(self.request.user):
            queryset = queryset.filter(modulo__proyecto__usuario=self.request.user, modulo__proyecto__fantasma=False)
        modulo_id = self.request.query_params.get('modulo')
        proyecto_id = self.request.query_params.get('proyecto')
        fase = self.request.query_params.get('fase')
        if modulo_id is not None:
            queryset = queryset.filter(modulo_id=modulo_id)
        if proyecto_id is not None:
            queryset = queryset.filter(modulo__proyecto_id=proyecto_id)
        if fase is not None:
            queryset = queryset.filter(fase=fase)
        return queryset.order_by('modulo_id', 'fase')

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied

        modulo = serializer.validated_data.get('modulo')
        if modulo and (not _is_admin(self.request.user)) and not _de_la_ferralla(self.request.user, modulo.proyecto):
            raise PermissionDenied('No puedes crear detalles tecnicos en proyectos de otro usuario')
        serializer.save()

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied

        modulo = serializer.validated_data.get('modulo') or serializer.instance.modulo
        if modulo and (not _is_admin(self.request.user)) and not _de_la_ferralla(self.request.user, modulo.proyecto):
            raise PermissionDenied('No puedes editar detalles tecnicos en proyectos de otro usuario')
        serializer.save()


class ModuloQueueViewSet(viewsets.ModelViewSet):
    """
    API endpoint para gestionar colas de módulos por proyecto.
    """
    queryset = ModuloQueue.objects.all()
    serializer_class = ModuloQueueSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = ModuloQueue.objects.all()
        if not _is_admin(self.request.user):
            queryset = queryset.filter(proyecto__usuario=self.request.user, proyecto__fantasma=False)
        proyecto_id = self.request.query_params.get('proyecto', None)
        if proyecto_id is not None:
            queryset = queryset.filter(proyecto_id=proyecto_id)
        return queryset


class ModuloQueueItemViewSet(viewsets.ModelViewSet):
    """
    API endpoint para gestionar items en la cola de módulos.
    """
    queryset = ModuloQueueItem.objects.select_related('modulo', 'modulo__proyecto').all().order_by('queue', 'position')
    serializer_class = ModuloQueueItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = ModuloQueueItem.objects.select_related('modulo', 'modulo__proyecto').all().order_by('position')
        if not _is_admin(self.request.user):
            queryset = queryset.filter(queue__proyecto__usuario=self.request.user, queue__proyecto__fantasma=False)
        queue_id = self.request.query_params.get('queue', None)
        proyecto_id = self.request.query_params.get('proyecto', None)
        if queue_id is not None:
            queryset = queryset.filter(queue_id=queue_id)
        if proyecto_id is not None:
            queryset = queryset.filter(queue__proyecto_id=proyecto_id)
        return queryset

    def perform_create(self, serializer):
        queue = serializer.validated_data.get('queue')
        if queue and (not _is_admin(self.request.user)) and not _de_la_ferralla(self.request.user, queue.proyecto):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('No puedes crear items en colas de otro usuario')
        serializer.save()

    @action(detail=False, methods=['post'])
    def reorder(self, request):
        """Reorder items in the queue. Expects: {items: [{id: X, position: Y}, ...]}"""
        items_data = request.data.get('items', [])
        for item_data in items_data:
            try:
                item = ModuloQueueItem.objects.get(id=item_data['id'])
                if not _is_admin(request.user) and not _de_la_ferralla(request.user, item.queue.proyecto):
                    continue
                item.position = item_data['position']
                item.save(update_fields=['position'])
            except ModuloQueueItem.DoesNotExist:
                pass

        return Response({'status': 'ok'})

# =============================================================================
# DEVICE PAIRING VIEWS
# =============================================================================
class DeviceViewSet(viewsets.ViewSet):
    """
    Endpoints for Mini-PC (Kiosk) pairing and operation.
    """
    permission_classes = [permissions.AllowAny] # We handle token auth manually for devices

    @action(detail=False, methods=['post'])
    def init(self, request):
        """
        Device requests a new pairing code.
        Option A: mesa_id provided → code saved to Mesa directly
        Option B: no mesa_id → code saved to PairingSession (flexible linking later)
        """
        from api.serializers import DeviceInitSerializer
        from api.models import PairingSession
        import secrets
        from django.utils import timezone
        
        serializer = DeviceInitSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)
            
        mesa_id = serializer.validated_data.get('mesa_id')
        
        # Option A: Mesa ID known
        if mesa_id:
            try:
                mesa = Mesa.objects.get(id=mesa_id)
            except Mesa.DoesNotExist:
                return Response({'detail': 'Mesa not found'}, status=404)
            
            # Reuse existing code if still valid
            if mesa.pairing_code and mesa.pairing_code_expires_at and mesa.pairing_code_expires_at > timezone.now():
                return Response({'pairing_code': mesa.pairing_code, 'expires_at': mesa.pairing_code_expires_at, 'mode': 'mesa'})
            
            # Generate new code
            code = secrets.token_hex(3).upper()
            mesa.pairing_code = code
            mesa.pairing_code_expires_at = timezone.now() + timezone.timedelta(minutes=2)
            mesa.save(update_fields=['pairing_code', 'pairing_code_expires_at'])
            return Response({'pairing_code': code, 'expires_at': mesa.pairing_code_expires_at, 'mode': 'mesa'})
        
        # Option B: No mesa_id - create a PairingSession
        # Check for existing valid session from this device (by code in request if refreshing)
        existing_code = request.data.get('existing_code')
        if existing_code:
            try:
                session = PairingSession.objects.get(pairing_code=existing_code)
                if session.expires_at > timezone.now():
                    return Response({
                        'pairing_code': session.pairing_code, 
                        'expires_at': session.expires_at,
                        'mode': 'session',
                        'mesa': session.mesa.id if session.mesa else None
                    })
            except PairingSession.DoesNotExist:
                pass
        
        # Housekeeping: an unpaired mini-PC asks for a fresh code every time
        # the previous one expires (2 min), so without this the table grows
        # forever. Unpaired sessions go after one hour; paired ones are kept
        # for a day so a device with bad Wi-Fi can still fetch its token.
        now = timezone.now()
        PairingSession.objects.filter(
            device_token_hash__isnull=True,
            expires_at__lt=now - timezone.timedelta(hours=1),
        ).delete()
        PairingSession.objects.filter(
            device_token_hash__isnull=False,
            expires_at__lt=now - timezone.timedelta(days=1),
        ).delete()

        # Generate new session
        code = secrets.token_hex(3).upper()
        expires_at = now + timezone.timedelta(minutes=2)
        session = PairingSession.objects.create(
            pairing_code=code,
            expires_at=expires_at,
            device_info={'user_agent': request.META.get('HTTP_USER_AGENT', 'unknown')}
        )
        return Response({
            'pairing_code': code, 
            'expires_at': expires_at,
            'mode': 'session'
        })

    @action(detail=False, methods=['get'])
    def status(self, request):
        """
        Device polls for pairing status using the code.
        Checks both Mesa (Option A) and PairingSession (Option B).
        """
        code = request.query_params.get('code')
        if not code:
            return Response({'detail': 'Code required'}, status=400)
            
        from django.utils import timezone
        from api.models import PairingSession
        
        # Option A: Check Mesa with this code
        mesa = Mesa.objects.filter(pairing_code=code).first()
        if mesa:
            # If the admin already paired this code, keep returning the
            # token until the mini-PC proves it received it by making an
            # authenticated request. Bad Wi-Fi can lose the first status
            # response; clearing here would strand the device in pairing.
            if mesa.pending_device_token:
                return Response({'status': 'PAIRED', 'device_token': mesa.pending_device_token, 'mesa_id': mesa.id})

            if mesa.pairing_code_expires_at and mesa.pairing_code_expires_at < timezone.now():
                return Response({'status': 'EXPIRED'})
                
            return Response({'status': 'WAITING', 'mode': 'mesa'})
        
        # Option B: Check PairingSession
        try:
            session = PairingSession.objects.get(pairing_code=code)
        except PairingSession.DoesNotExist:
            return Response({'status': 'EXPIRED'})
        
        # Check if session has been linked to a mesa and has a token
        if session.device_token_hash and session.mesa:
            # Token was generated. Return it idempotently until the
            # device authenticates successfully; then _authenticate_device
            # clears mesa.pending_device_token.
            if session.mesa.pending_device_token:
                if session.mesa.device_token_hash != session.device_token_hash:
                    session.mesa.device_token_hash = session.device_token_hash
                    session.mesa.save(update_fields=['device_token_hash'])
                return Response({
                    'status': 'PAIRED',
                    'device_token': session.mesa.pending_device_token,
                    'mesa_id': session.mesa.id,
                })

            # The token was already consumed (or the mesa was unbound or
            # re-paired). A device still polling this code has nothing left
            # to fetch, so tell it to start over instead of answering PAIRED
            # without a token, which the visor would poll forever.
            return Response({'status': 'EXPIRED'})

        if session.expires_at < timezone.now():
            return Response({'status': 'EXPIRED'})
        
        return Response({'status': 'WAITING', 'mode': 'session'})

    @action(detail=False, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def pair(self, request):
        """
        Dashboard confirms pairing for a mesa and code.
        Supports linking via Mesa directly (Option A) or via Session (Option B).
        """
        from api.serializers import DevicePairSerializer
        from api.models import PairingSession
        import secrets
        import hashlib
        
        serializer = DevicePairSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)
            
        mesa_id = serializer.validated_data.get('mesa_id')
        code = serializer.validated_data.get('pairing_code')
        
        try:
            mesa = Mesa.objects.get(id=mesa_id)
        except Mesa.DoesNotExist:
            return Response({'detail': 'Mesa not found'}, status=404)
        
        # Ensure user can pair this mesa.
        if not _is_admin(request.user) and mesa.usuario_id != request.user.id:
            return Response({'detail': 'Forbidden'}, status=403)

        # Check if code matches Mesa (Option A)
        using_mesa_code = False
        if mesa.pairing_code == code:
            using_mesa_code = True
            from django.utils import timezone
            if not mesa.pairing_code_expires_at or mesa.pairing_code_expires_at < timezone.now():
                return Response({'detail': 'Pairing code expired'}, status=400)
        else:
            # Check if code matches a Session (Option B)
            try:
                session = PairingSession.objects.get(pairing_code=code)
                from django.utils import timezone
                if session.expires_at < timezone.now():
                    return Response({'detail': 'Pairing code expired'}, status=400)
                # Link session to this mesa
                session.mesa = mesa
            except PairingSession.DoesNotExist:
                return Response({'detail': 'Invalid pairing code'}, status=400)
        
        # Generate Token
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        
        # Save token to Mesa
        mesa.device_token_hash = token_hash
        # Store raw token temporarily for retrieval by device (via status endpoint)
        mesa.pending_device_token = raw_token
        update_fields = ['device_token_hash', 'pending_device_token']
        if not using_mesa_code:
            mesa.pairing_code = None
            mesa.pairing_code_expires_at = None
            update_fields.extend(['pairing_code', 'pairing_code_expires_at'])
        mesa.save(update_fields=update_fields)
        
        # If using session, save token hash there too so status check knows it's done
        if 'session' in locals() and session:
            session.device_token_hash = token_hash
            session.save(update_fields=['mesa', 'device_token_hash'])
        
        return Response({'status': 'ok'})

    @action(detail=False, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def unbind(self, request):
        """
        Unbind a device from a Mesa. Called from Dashboard.
        Requires: mesa_id
        """
        from api.models import PairingSession

        mesa_id = request.data.get('mesa_id')
        if not mesa_id:
            return Response({'detail': 'mesa_id required'}, status=400)
        
        try:
            mesa = Mesa.objects.get(id=mesa_id)
        except Mesa.DoesNotExist:
            return Response({'detail': 'Mesa not found'}, status=404)

        if not _is_admin(request.user) and mesa.usuario_id != request.user.id:
            return Response({'detail': 'Forbidden'}, status=403)
        
        if not mesa.device_token_hash:
            return Response({'detail': 'Mesa has no linked device'}, status=400)
        
        # Clear device link. Sessions that pointed at this mesa go too:
        # otherwise a device still polling one of those codes would be told
        # it is PAIRED with no token to fetch.
        mesa.device_token_hash = None
        mesa.pending_device_token = None
        mesa.pairing_code = None
        mesa.pairing_code_expires_at = None
        mesa.save(update_fields=[
            'device_token_hash', 'pending_device_token',
            'pairing_code', 'pairing_code_expires_at',
        ])
        PairingSession.objects.filter(mesa=mesa).delete()

        return Response({'status': 'ok'})

    @action(detail=False, methods=['post'])
    def heartbeat(self, request):
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)
            
        from api.serializers import DeviceHeartbeatSerializer
        from django.utils import timezone
        
        serializer = DeviceHeartbeatSerializer(data=request.data)
        fields = ['last_seen']
        mesa.last_seen = timezone.now()
        if serializer.is_valid():
            data = serializer.validated_data
            if 'capture_service_online' in data:
                mesa.capture_service_online = data['capture_service_online']
                fields.append('capture_service_online')
            if 'camera_sharpness' in data:
                mesa.camera_sharpness = data['camera_sharpness'] or None
                fields.append('camera_sharpness')
        mesa.save(update_fields=fields)

        return Response({'status': 'ok'})

    @action(detail=False, methods=['get'], url_path='config')
    def capture_config(self, request):
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)

        profile, _ = UserProfile.objects.get_or_create(user=mesa.usuario)
        mesa.capture_config_requested_at = timezone.now()
        mesa.save(update_fields=['capture_config_requested_at'])
        from api.turnos import dias_de_captura, turnos_de
        # Los dias de los turnos (y el siguiente si uno cruza la medianoche).
        active_days = dias_de_captura(turnos_de(profile))
        # El mini-PC captura desde media hora antes de los turnos hasta media
        # hora despues; los turnos los fija la ferralla.
        window_start, window_end = _capture_window(profile)
        return Response({
            'revision': mesa.capture_config_revision,
            'mesa_id': mesa.id,
            'mesa_name': mesa.nombre,
            'schedule': {
                'active_days': active_days,
                'start_time': window_start,
                'end_time': window_end,
                'interval_seconds': profile.capture_interval_seconds,
            },
            'camera': {
                'image_rotation': mesa.image_rotation,
            },
        })

    @action(detail=False, methods=['post'], url_path='logs')
    def subir_log(self, request):
        """El servicio de captura sube las lineas nuevas de sus logs (se
        guardan 90 dias por mesa)."""
        from datetime import timedelta

        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)
        fichero = request.data.get('fichero')
        contenido = request.data.get('contenido')
        if fichero not in LogMiniPC.FICHEROS or not isinstance(contenido, str):
            return Response({'detail': 'Fichero o contenido no valido.'}, status=400)
        if len(contenido) > 512 * 1024:
            return Response({'detail': 'Contenido demasiado grande.'}, status=413)
        contenido = contenido.replace('\x00', '')
        if contenido.strip():
            LogMiniPC.objects.create(mesa=mesa, fichero=fichero, contenido=contenido)
        LogMiniPC.objects.filter(
            mesa=mesa, recibido_at__lt=timezone.now() - timedelta(days=90),
        ).delete()
        return Response({'status': 'ok'}, status=201)

    @action(detail=False, methods=['post'], url_path='config-ack')
    def capture_config_ack(self, request):
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)

        serializer = DeviceCaptureConfigAckSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        revision = data['revision']
        if revision > mesa.capture_config_revision:
            return Response(
                {'detail': 'Revision desconocida para esta mesa.'},
                status=409,
            )

        now = timezone.now()
        fields = ['capture_config_requested_at']
        mesa.capture_config_requested_at = now
        if data['status'] == 'applied':
            if revision >= mesa.capture_config_applied_revision:
                mesa.capture_config_applied_revision = revision
                mesa.capture_config_applied_at = now
                fields.extend([
                    'capture_config_applied_revision',
                    'capture_config_applied_at',
                ])
            if revision == mesa.capture_config_revision:
                mesa.capture_config_error = ''
                fields.append('capture_config_error')
        elif revision == mesa.capture_config_revision:
            mesa.capture_config_error = data['error'].strip()
            fields.append('capture_config_error')
        mesa.save(update_fields=list(dict.fromkeys(fields)))

        return Response({
            'status': 'ok',
            'desired_revision': mesa.capture_config_revision,
            'applied_revision': mesa.capture_config_applied_revision,
        })

    @action(detail=False, methods=['post'])
    def set_index(self, request):
        """
        Updates the current_image_index for the mesa.
        -1 = Calibration Grid
        0+ = Image Index
        """
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)
        en_pausa = _respuesta_si_en_pausa(mesa)
        if en_pausa:
            return en_pausa

        index = request.data.get('index')
        if index is None:
            return Response({'detail': 'Index required'}, status=400)
        try:
            index = int(index)
        except (TypeError, ValueError):
            return Response({'detail': 'Index must be an integer'}, status=400)
        with transaction.atomic():
            mesa = Mesa.objects.select_for_update().get(pk=mesa.pk)
            if request.data.get('revision'):
                registrar_revision(mesa)
            mesa.current_image_index = index
            mesa.save(update_fields=['current_image_index', 'ultima_actualizacion'])
            record_step(mesa, index)
            register_superior_demand_for_mesa(mesa)
        return Response({'status': 'ok', 'index': mesa.current_image_index})

    @action(detail=False, methods=['get'])
    def current_item(self, request):
        """
        Device-friendly current item endpoint.
        Returns current MOSTRANDO item plus preloaded image list for that modulo/fase.
        """
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)

        from api.models import MesaQueueStatus

        # The player heals itself: if nothing is showing but work is queued
        # (fresh plan, replan), take the first item without waiting for a
        # dashboard poll to do it.
        _promote_next_if_idle(mesa)

        item = mesa.queue_items.select_related(
            'modulo', 'modulo__proyecto', 'imagen', 'mesa'
        ).filter(status=MesaQueueStatus.MOSTRANDO).first()

        if not item:
            return Response(None)

        images = list(Imagen.objects.filter(
            modulo_id=item.modulo_id,
            fase=item.fase,
            activo=True
        ).order_by('orden'))
        item.modulo.queue_active_images = images
        item_data = MesaQueueItemSerializer(item, context={'request': request}).data
        images_data = ImagenSerializer(images, many=True, context={'request': request}).data
        if mesa.id in _mesas_sin_camara():
            # El player hace la foto (y espera a la camara) cuando el nombre
            # del fichero lleva 'check' o 'foto'. Con '#/sin-camara' carga la
            # misma imagen pero ya no lo reconoce: el paso visual queda para
            # revisar a ojo.
            for image in images_data:
                for campo in ('url', 'src'):
                    if image.get(campo):
                        image[campo] = f"{image[campo]}#/sin-camara"
        item_data['images'] = images_data
        return Response(item_data)

    @action(detail=False, methods=['post'])
    def mark_done(self, request):
        """
        Mark current MOSTRANDO item as HECHO from player/device token
        and auto-promote next EN_COLA item.
        """
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)
        en_pausa = _respuesta_si_en_pausa(mesa)
        if en_pausa:
            return en_pausa

        from api.models import MesaQueueStatus

        # Player and supervisor can both finish the same item; lock the mesa
        # so only one of them promotes the next one (same discipline as
        # queue_sync.py).
        with transaction.atomic():
            mesa = Mesa.objects.select_for_update().get(pk=mesa.pk)
            current_item = (
                mesa.queue_items.select_for_update()
                .filter(status=MesaQueueStatus.MOSTRANDO).first()
            )
            if not current_item:
                return Response({'detail': 'No item currently showing'}, status=404)

            if request.data.get('revision'):
                registrar_revision(mesa)
            current_item.marcar_hecho(user=None)

            if not activar_siguiente(mesa, (
                mesa.queue_items.select_for_update()
                .filter(status=MesaQueueStatus.EN_COLA).order_by('position', 'id')
            )):
                reconcile_superior_queue_if_adaptive(mesa.grupo)

        return Response({'status': 'ok'})

    @action(detail=False, methods=['post'])
    def volver_anterior(self, request):
        """Doble atras en la primera imagen: vuelve al ultimo modulo terminado
        en la mesa (se paso sin querer). Solo si lo de ahora no ha avanzado."""
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)
        en_pausa = _respuesta_si_en_pausa(mesa)
        if en_pausa:
            return en_pausa
        return _volver_al_anterior(mesa)

    @action(detail=False, methods=['post'])
    def upload_foto(self, request):
        """
        Upload a fabrication photo from the mini-PC camera service.
        Accepts device Bearer auth OR user Token auth (supervisor mode).
        Expects multipart form with:
        - 'foto': the image file
        - 'modulo_id': int
        - 'fase': 'INFERIOR' or 'SUPERIOR'
        - 'paso': int (0-based image index)
        - 'imagen_id': int (optional, the blueprint image being projected)
        - 'mesa_id': int (required when using user Token auth)
        - 'check': 'true' to validate colors against modulo.codigos_color

        Every capture is stored as an independent historical event. Repeating
        a step, moving backwards, or restarting a phase never overwrites the
        evidence captured previously.
        """
        import os
        from django.conf import settings as django_settings
        from api.models import Fase

        mesa = self._authenticate_device(request)
        if not mesa:
            if hasattr(request, 'user') and request.user and request.user.is_authenticated:
                mesa_id = request.data.get('mesa_id')
                if mesa_id:
                    mesa = Mesa.objects.filter(id=mesa_id).first()
                if not mesa:
                    return Response({'detail': 'mesa_id required for user auth'}, status=400)
            else:
                return Response({'detail': 'Unauthorized'}, status=401)

        foto_file = request.FILES.get('foto')
        if not foto_file:
            return Response({'detail': 'foto file required'}, status=400)

        modulo_id = request.data.get('modulo_id')
        fase = request.data.get('fase')
        paso = request.data.get('paso')
        imagen_id = request.data.get('imagen_id')
        run_check = str(request.data.get('check', '')).lower() in ('true', '1', 'yes')

        # Trace incoming uploads so we can confirm whether the visor
        # reached the endpoint at all (since F12 isn't usable in kiosk).
        print(
            f'[upload_foto] mesa={mesa.id if mesa else "?"} '
            f'modulo_id={modulo_id} fase={fase} paso={paso} '
            f'run_check={run_check}',
            flush=True,
        )

        if not all([modulo_id, fase, paso is not None]):
            return Response({'detail': 'modulo_id, fase, and paso are required'}, status=400)

        try:
            modulo = Modulo.objects.select_related('proyecto').get(id=modulo_id)
        except Modulo.DoesNotExist:
            return Response({'detail': 'Modulo not found'}, status=404)

        if fase not in [Fase.INFERIOR, Fase.SUPERIOR]:
            return Response({'detail': 'fase must be INFERIOR or SUPERIOR'}, status=400)

        imagen_ref = None
        if imagen_id:
            try:
                imagen_ref = Imagen.objects.get(id=imagen_id)
            except Imagen.DoesNotExist:
                pass

        foto_bytes = foto_file.read()

        proyecto_id = modulo.proyecto_id
        media_path = os.path.join('fotos', str(proyecto_id), str(modulo.id))
        full_dir = os.path.join(django_settings.MEDIA_ROOT, media_path)
        os.makedirs(full_dir, exist_ok=True)

        fase_pref = 'INF' if fase == Fase.INFERIOR else 'SUP'
        ext = os.path.splitext(foto_file.name)[1].lower() or '.jpg'
        safe_modulo = ''.join(
            c if c.isalnum() or c in '-_' else '_'
            for c in (modulo.nombre or '')
        ) or f'modulo{modulo.id}'
        capture_timestamp = timezone.localtime(timezone.now()).strftime(
            '%Y%m%d_%H%M%S_%f'
        )
        capture_suffix = uuid.uuid4().hex[:8]
        filename = (
            f"{safe_modulo}_{fase_pref}_paso{int(paso)}_"
            f"{capture_timestamp}_{capture_suffix}{ext}"
        )
        file_path = os.path.join(full_dir, filename)
        url = f'/media/{media_path}/{filename}'

        with open(file_path, 'wb') as destination:
            destination.write(foto_bytes)

        check_result = None
        check_detail = None
        annotated_b64 = None
        annotated_filename = None
        if run_check:
            test_mode = os.environ.get('COLOR_CHECK_TEST_MODE', '').strip().lower()
            debug_mode = os.environ.get('COLOR_CHECK_DEBUG', '').strip().lower() in ('1', 'true', 'yes')
            if test_mode == 'always_true':
                check_result = True
                check_detail = {'mode': 'always_true_test'}
            elif test_mode == 'always_false':
                check_result = False
                check_detail = {'mode': 'always_false_test'}
            elif test_mode == 'random':
                import random
                check_result = random.choice([True, False])
                check_detail = {'mode': 'random_test', 'roll': check_result}
            else:
                try:
                    from api.color_detection import detect_colors, annotate_image
                    result = detect_colors(
                        foto_bytes,
                        modulo.codigos_color or '',
                        debug=debug_mode,
                    )
                    check_result = bool(result.get('valid'))
                    check_detail = result

                    # Debug mode: render the annotated overlay in
                    # memory and ship the bytes back to the visor as
                    # base64. We DON'T persist the overlay on Railway
                    # storage -- the visor will mirror it to Drive
                    # via the local capture service. Drive is the
                    # only place the annotated image lives.
                    if debug_mode:
                        try:
                            import base64
                            annotated_bytes = annotate_image(
                                foto_bytes,
                                result.get('detections', []),
                                detection_roi=result.get('detection_roi'),
                            )
                            annotated_b64 = base64.b64encode(
                                annotated_bytes
                            ).decode('ascii')
                            # Each call gets its own filename so Drive
                            # keeps the full history of a paso under
                            # debug/<date>/ instead of overwriting on
                            # every retry. The date is already in the
                            # folder, so just HH-MM-SS is enough.
                            ts = timezone.localtime(timezone.now()).strftime('%H-%M-%S')
                            annotated_filename = (
                                f"{safe_modulo}_{fase_pref}_paso{int(paso)}_{ts}_annotated.jpg"
                            )
                            print(
                                f'[debug-check] annotated for {modulo.nombre} '
                                f'{fase_pref}-paso{paso}: '
                                f'detections={len(result["detections"])} '
                                f'bytes={len(annotated_bytes)} '
                                f'b64_len={len(annotated_b64)}',
                                flush=True,
                            )
                        except Exception as exc:
                            check_detail['annotation_error'] = str(exc)
                            print(
                                f'[debug-check] annotate FAILED for {modulo.nombre}: {exc}',
                                flush=True,
                            )
                    elif debug_mode:
                        print(
                            f'[debug-check] no detections for {modulo.nombre} '
                            f'{fase_pref}-paso{paso} - skipping annotation',
                            flush=True,
                        )
                except Exception as exc:
                    check_result = False
                    check_detail = {'error': str(exc)}

        try:
            foto = FotoFabricacion.objects.create(
                modulo=modulo,
                fase=fase,
                paso=int(paso),
                mesa=mesa,
                imagen_referencia=imagen_ref,
                url=url,
                filename_original=foto_file.name,
                file_size=len(foto_bytes),
                check_result=check_result,
                check_detail=check_detail,
            )
        except Exception:
            # The file is written first so a DB failure must not leave an
            # unreferenced capture behind on the Railway volume.
            try:
                os.remove(file_path)
            except OSError:
                pass
            raise

        # Mirror the result on the mesa so both the player and the
        # supervisor visor can react to it via the polling state.
        if run_check:
            mesa.check_overlay = 'success' if check_result else 'error'
            mesa.save(update_fields=['check_overlay', 'ultima_actualizacion'])

        serializer = FotoFabricacionSerializer(foto)
        data = serializer.data
        # Debug-only top-level fields: never persisted, only used by
        # the visor to push the annotated image to Drive and then
        # forget about it. Stripped automatically when COLOR_CHECK_DEBUG
        # is off.
        if annotated_b64:
            data['annotated_jpeg_b64'] = annotated_b64
            data['annotated_filename'] = annotated_filename
        return Response(data, status=201)

    @action(detail=False, methods=['post'])
    def notify_no_camera(self, request):
        """Visor reports that the local capture service didn't answer
        after the retry budget on a _check slide. Block both views via
        mesa.check_overlay = 'no_camera'."""
        mesa = self._authenticate_device(request)
        if not mesa:
            if hasattr(request, 'user') and request.user and request.user.is_authenticated:
                mesa_id = request.data.get('mesa_id')
                if mesa_id:
                    mesa = Mesa.objects.filter(id=mesa_id).first()
                if not mesa:
                    return Response({'detail': 'mesa_id required for user auth'}, status=400)
            else:
                return Response({'detail': 'Unauthorized'}, status=401)

        mesa.check_overlay = 'no_camera'
        mesa.save(update_fields=['check_overlay', 'ultima_actualizacion'])
        return Response({'status': 'ok', 'check_overlay': 'no_camera'})

    @action(detail=False, methods=['post'])
    def clear_check_overlay(self, request):
        """Clear the mesa.check_overlay block. Accepts both the device
        bearer token (operator at the mini-PC) and a logged-in user
        (supervisor at the dashboard). When we add unlock auditing,
        this is the single insertion point."""
        mesa = self._authenticate_device(request)
        if not mesa:
            if hasattr(request, 'user') and request.user and request.user.is_authenticated:
                mesa_id = request.data.get('mesa_id')
                if mesa_id:
                    mesa = Mesa.objects.filter(id=mesa_id).first()
                if not mesa:
                    return Response({'detail': 'mesa_id required for user auth'}, status=400)
            else:
                return Response({'detail': 'Unauthorized'}, status=401)

        mesa.check_overlay = None
        mesa.save(update_fields=['check_overlay', 'ultima_actualizacion'])
        return Response({'status': 'ok', 'check_overlay': None})

    @action(detail=False, methods=['get'])
    def state(self, request):
        mesa = self._authenticate_device(request)
        if not mesa:
            return Response({'detail': 'Unauthorized'}, status=401)

        from api.serializers import MesaStateSerializer
        serializer = MesaStateSerializer(mesa)
        return Response(serializer.data)
        
    @action(detail=False, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def revoke(self, request):
        # Admin action (normally authenticated, for PoC maybe just open or requires Secret)
        # Let's assume simple Mesa ID + Secret Header
        # Or just Dashboard authenticated. For PoC let's use standard IsAuthenticated if called from Dash.
        # If called from Device? A device shouldn't revoke itself easily?
        # User request: "POST /api/device/revoke ... Protect with X-Setup-Key"
        
        import os
        from api.models import PairingSession

        setup_key = request.headers.get('X-Setup-Key')
        expected_setup_key = os.environ.get('DEVICE_SETUP_KEY')
        has_valid_setup_key = bool(expected_setup_key and setup_key == expected_setup_key)
        if not has_valid_setup_key and not _is_admin(request.user):
            return Response({'detail': 'Forbidden'}, status=403)

        mesa_id = request.data.get('mesa_id')
        if not mesa_id:
             return Response({'detail': 'mesa_id required'}, status=400)
             
        try:
            mesa = Mesa.objects.get(id=mesa_id)
            mesa.device_token_hash = None
            mesa.pending_device_token = None
            mesa.pairing_code = None
            mesa.pairing_code_expires_at = None
            mesa.save()
            PairingSession.objects.filter(mesa=mesa).delete()
            return Response({'status': 'revoked'})
        except Mesa.DoesNotExist:
            return Response({'detail': 'Mesa not found'}, status=404)

    def _authenticate_device(self, request):
        """Helper to validate Bearer token against hashes."""
        import hashlib
        auth_header = request.headers.get('Authorization')
        token = None
        token_source = None

        if auth_header and auth_header.startswith('Bearer '):
            token = auth_header.split(' ')[1]
            token_source = 'bearer'
        elif request.query_params.get('token'):
            token = request.query_params.get('token')
            token_source = 'query'

        if not token or token.lower() in ['undefined', 'null', '']:
            return None

        token_hash = hashlib.sha256(token.encode()).hexdigest()
        mesa = Mesa.objects.filter(device_token_hash=token_hash).first()
        if mesa is not None:
            # Lets MediaCookieMiddleware hand the kiosk its /media/ cookie.
            request._request.moden_device_token = token

        # Temporary auth tracing for the recurring re-pair loop on the
        # mini-PC. Logs only the first 8 chars of the token + the hash
        # prefix so we can correlate with the BD without exposing
        # credentials. Match=None means 'no Mesa has this hash' -> 401.
        if mesa is None:
            print(
                f'[auth] MISS token={token[:8]}… hash={token_hash[:12]}… '
                f'src={token_source} path={request.path}',
                flush=True,
            )

        if mesa is not None and mesa.pending_device_token:
            # The device has now authenticated with the pending token, so
            # it is safe to remove the temporary raw token and any pairing
            # code. Until this point /device/status remains idempotent for
            # poor network links where the first token response is lost.
            mesa.pending_device_token = None
            mesa.pairing_code = None
            mesa.pairing_code_expires_at = None
            mesa.save(update_fields=['pending_device_token', 'pairing_code', 'pairing_code_expires_at'])

        return mesa


class MesaQueueItemViewSet(viewsets.ModelViewSet):
    """
    API endpoint para gestionar items en la cola de mesas (WorkItems).
    """
    queryset = MesaQueueItem.objects.select_related(
        'mesa', 'modulo', 'modulo__proyecto', 'imagen'
    ).all().order_by('mesa', 'position')
    serializer_class = MesaQueueItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = (
            MesaQueueItem.objects
            .select_related('mesa', 'modulo', 'modulo__proyecto', 'imagen')
            .prefetch_related(
                'modulo__detalles_fase',
                Prefetch(
                    'modulo__imagenes',
                    queryset=Imagen.objects.filter(activo=True).only(
                        'id', 'modulo_id', 'fase'
                    ),
                    to_attr='queue_active_images',
                ),
            )
            .all()
            .order_by('position')
        )
        if not _is_admin(self.request.user):
            queryset = queryset.filter(mesa__usuario=self.request.user)
        mesa_id = self.request.query_params.get('mesa', None)
        status_filter = self.request.query_params.get('status', None)
        if mesa_id is not None:
            queryset = queryset.filter(mesa_id=mesa_id)
        if status_filter is not None:
            queryset = queryset.filter(status=status_filter)
        return queryset

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        # Compute the dificultad scale once per request so every item in
        # the returned queue shares the same reference (100 = ferralla
        # average). Same helper used by the stats endpoint.
        user = self.request.user if hasattr(self, 'request') else None
        ctx['dificultad_scale'] = _compute_dificultad_scale(user)
        return ctx

    @action(detail=True, methods=['post'], url_path='mark_done')
    def mark_done(self, request, pk=None):
        """
        Marks a MesaQueueItem as HECHO. Also flips the matching Modulo
        phase boolean (inferior_hecho / superior_hecho) so the module
        eventually transitions to COMPLETADO / CERRADO.
        """
        item = self.get_object()
        en_pausa = _respuesta_si_en_pausa(item.mesa)
        if en_pausa:
            return en_pausa
        item.marcar_hecho(user=request.user)
        reconcile_superior_queue_if_adaptive(item.mesa.grupo)

        serializer = self.get_serializer(item)
        return Response(serializer.data)

    def perform_create(self, serializer):
        mesa = serializer.validated_data.get('mesa')
        if mesa and (not _is_admin(self.request.user)) and mesa.usuario_id != self.request.user.id:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('No puedes crear items en mesas de otro usuario')
        try:
            item = serializer.save()
        except IntegrityError:
            raise ValidationError('Esta fase ya tiene una asignacion activa en otra mesa')
        except ValueError as exc:
            raise ValidationError(str(exc))
        from api.models import MesaQueueStatus
        
        # Check if there are any active items (MOSTRANDO)
        # If not, auto-promote this new item
        active_exists = MesaQueueItem.objects.filter(
            mesa=item.mesa,
            status=MesaQueueStatus.MOSTRANDO
        ).exists()
        
        if not active_exists:
            activate_queue_item(item.mesa, item)

    def perform_update(self, serializer):
        if not _is_admin(self.request.user) and any(
            field in serializer.validated_data for field in ('mesa', 'position')
        ):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('Solo admin puede mover o reordenar modulos entre mesas')
        mesa = serializer.validated_data.get('mesa')
        if mesa and (not _is_admin(self.request.user)) and mesa.usuario_id != self.request.user.id:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('No puedes mover items a mesas de otro usuario')
        try:
            serializer.save()
        except IntegrityError:
            raise ValidationError('No se pudo mover: esta fase ya tiene una asignacion activa')
        except ValueError as exc:
            raise ValidationError(str(exc))

    def perform_destroy(self, instance):
        from api.models import MesaQueueStatus
        mesa = instance.mesa
        was_mostrando = (instance.status == MesaQueueStatus.MOSTRANDO)
        
        # Perform deletion
        instance.delete()
        
        # If we deleted the active item, promote the next one
        if was_mostrando:
            next_item = siguiente_activable(mesa, MesaQueueItem.objects.filter(
                mesa=mesa,
                status=MesaQueueStatus.EN_COLA
            ).order_by('position', 'id'))
            activate_queue_item(mesa, next_item)

    @action(detail=True, methods=['post'])
    def marcar_hecho(self, request, pk=None):
        """Mark a work item as done."""
        item = self.get_object()
        from api.models import MesaQueueStatus

        previous_status = item.status
        mesa = item.mesa
        en_pausa = _respuesta_si_en_pausa(mesa)
        if en_pausa:
            return en_pausa
        item.marcar_hecho(user=request.user)

        # Auto-advance only if the item was currently showing.
        reconciled = False
        if previous_status == MesaQueueStatus.MOSTRANDO:
            reconciled = activar_siguiente(mesa, MesaQueueItem.objects.filter(
                mesa=mesa,
                status=MesaQueueStatus.EN_COLA
            ).order_by('position', 'id'))

        if not reconciled:
            reconcile_superior_queue_if_adaptive(mesa.grupo)

        serializer = self.get_serializer(item)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def mostrar(self, request, pk=None):
        """Set this item as the one currently showing."""
        from api.models import MesaQueueStatus
        item = self.get_object()
        mesa = item.mesa
        en_pausa = _respuesta_si_en_pausa(mesa)
        if en_pausa:
            return en_pausa
        # Whatever was showing steps aside but remembers its image.
        for displaced in MesaQueueItem.objects.filter(
            mesa=mesa,
            status=MesaQueueStatus.MOSTRANDO,
        ).exclude(id=item.id):
            displaced.status = MesaQueueStatus.EN_COLA
            displaced.save(update_fields=['status'])
            stash_showing_progress(displaced, mesa.current_image_index)
        # Elegido a mano: aunque su proyecto espere al anterior.
        activate_queue_item(mesa, item, forzar=True)
        serializer = self.get_serializer(item)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def move(self, request, pk=None):
        """Move an item to another mesa with explicit business rules."""
        from api.models import Mesa, MesaQueueStatus

        if not _is_admin(request.user):
            return Response(
                {'detail': 'Solo admin puede mover modulos entre mesas.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        item = self.get_object()
        target_mesa_id = request.data.get('mesa')
        target_position = request.data.get('position', item.position)

        if target_mesa_id in [None, '']:
            raise ValidationError({'mesa': 'Campo requerido'})

        try:
            target_mesa_id = int(target_mesa_id)
        except (TypeError, ValueError):
            raise ValidationError({'mesa': 'Mesa invalida'})

        try:
            target_position = int(target_position)
        except (TypeError, ValueError):
            raise ValidationError({'position': 'Position must be an integer'})

        try:
            target_mesa = Mesa.objects.get(id=target_mesa_id)
        except Mesa.DoesNotExist:
            raise ValidationError({'mesa': 'Mesa destino no existe'})

        if (not _is_admin(request.user)) and target_mesa.usuario_id != request.user.id:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('No puedes mover items a mesas de otro usuario')

        if item.status == MesaQueueStatus.MOSTRANDO and target_mesa.id != item.mesa_id:
            raise ValidationError('No se puede mover entre mesas un item con estado MOSTRANDO')

        conflict = MesaQueueItem.objects.select_related('mesa').filter(
            modulo=item.modulo,
            fase=item.fase,
            status__in=[MesaQueueStatus.EN_COLA, MesaQueueStatus.MOSTRANDO],
        ).exclude(id=item.id).first()
        if conflict:
            raise ValidationError(f'Esta fase ya esta asignada a {conflict.mesa.nombre}')

        item.mesa = target_mesa
        item.position = max(0, target_position)
        try:
            item.save(update_fields=['mesa', 'position'])
        except IntegrityError:
            raise ValidationError('No se pudo mover: esta fase ya tiene una asignacion activa')
        except ValueError as exc:
            raise ValidationError(str(exc))

        serializer = self.get_serializer(item)
        return Response(serializer.data)

    @action(detail=False, methods=['post'])
    def reorder(self, request):
        """Reorder items in the mesa queue. Expects: {items: [{id: X, position: Y}, ...]}

        La ferralla puede ordenar sus mesas. Si toca una mesa superior, su
        grupo pasa a orden manual: el automatismo deja de reordenar y solo
        anade al final lo que falte, hasta que vuelvan al modo automatico.
        """
        items_data = request.data.get('items', [])
        es_admin = _is_admin(request.user)
        cambios = []
        for item_data in items_data:
            try:
                item = MesaQueueItem.objects.select_related('mesa__grupo').get(id=item_data['id'])
            except (MesaQueueItem.DoesNotExist, KeyError, TypeError):
                continue
            if not es_admin and item.mesa.usuario_id != request.user.id:
                continue
            cambios.append((item, item_data.get('position', item.position)))
        # La cola de una superior solo se ordena a mano contando la incidencia
        # (la de su linea); la de bastidores va por /grupos-bastidor/reorder/.
        incidencias = {}
        if not es_admin:
            for item, _ in cambios:
                grupo = item.mesa.grupo
                if item.mesa.tipo != MesaTipo.SUPERIOR or grupo is None or grupo.id in incidencias:
                    continue
                incidencia = _incidencia_orden_abierta(
                    request.user, request.data.get('incidencia'), grupo_mesas=grupo,
                )
                if incidencia is None:
                    return Response({'detail': SUPERIOR_SIN_INCIDENCIA}, status=status.HTTP_403_FORBIDDEN)
                incidencias[grupo.id] = incidencia
        mesas_tocadas = {}
        with transaction.atomic():
            for item, position in cambios:
                item.position = position
                item.save(update_fields=['position'])
                mesas_tocadas[item.mesa_id] = item.mesa
            for incidencia in incidencias.values():
                _sumar_cambio_orden(incidencia)
            for mesa in mesas_tocadas.values():
                if mesa.tipo == MesaTipo.SUPERIOR:
                    # Lo que queda primero es lo que se proyecta.
                    _mostrar_la_primera_superior(mesa)
                grupo = mesa.grupo
                if (
                    mesa.tipo == MesaTipo.SUPERIOR
                    and grupo is not None
                    and grupo.estrategia_cola_superior != EstrategiaColaSuperior.MANUAL
                ):
                    grupo.estrategia_cola_superior_previa = grupo.estrategia_cola_superior
                    grupo.estrategia_cola_superior = EstrategiaColaSuperior.MANUAL
                    grupo.save(update_fields=['estrategia_cola_superior', 'estrategia_cola_superior_previa'])
        return Response({'status': 'ok'})


class FotoFabricacionViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint to list/retrieve fabrication photos.
    Filterable by modulo, proyecto, grupo_bastidor, fase.
    """
    queryset = FotoFabricacion.objects.select_related(
        'modulo', 'modulo__proyecto',
        'modulo__grupo_bastidor', 'mesa', 'imagen_referencia'
    ).all()
    serializer_class = FotoFabricacionSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    @staticmethod
    def _parse_id_list(values):
        ids = []
        for value in values:
            if value in [None, '']:
                continue
            for part in str(value).split(','):
                part = part.strip()
                if not part:
                    continue
                try:
                    ids.append(int(part))
                except (TypeError, ValueError):
                    continue
        return ids

    def _get_grupo_bastidor_ids(self, request):
        return self._parse_id_list(request.query_params.getlist('grupo_bastidor'))

    def _get_modulo_ids(self, request):
        return self._parse_id_list(request.query_params.getlist('modulo'))

    def get_queryset(self):
        queryset = FotoFabricacion.objects.select_related(
            'modulo', 'modulo__proyecto',
            'modulo__grupo_bastidor', 'mesa'
        ).all()

        if not _is_admin(self.request.user):
            queryset = queryset.filter(modulo__proyecto__usuario=self.request.user, modulo__proyecto__fantasma=False)

        modulo_ids = self._get_modulo_ids(self.request)
        proyecto_id = self.request.query_params.get('proyecto')
        grupo_bastidor_ids = self._get_grupo_bastidor_ids(self.request)
        fase = self.request.query_params.get('fase')

        if modulo_ids:
            queryset = queryset.filter(modulo_id__in=modulo_ids)
        if proyecto_id:
            queryset = queryset.filter(modulo__proyecto_id=proyecto_id)
        if grupo_bastidor_ids:
            # Las partes de un bastidor dividido cuelgan de su raiz.
            ids_con_divisiones = list(
                GrupoBastidor.objects.filter(
                    Q(id__in=grupo_bastidor_ids) | Q(dividido_de_id__in=grupo_bastidor_ids)
                ).values_list('id', flat=True)
            )
            queryset = queryset.filter(modulo__grupo_bastidor_id__in=ids_con_divisiones)
        if fase:
            queryset = queryset.filter(fase=fase)

        if grupo_bastidor_ids or modulo_ids:
            return queryset.order_by(
                'modulo__grupo_bastidor__indice',
                'modulo__orden_intra',
                'modulo__nombre',
                'fase',
                'paso',
                'capturada_at',
            )
        return queryset.order_by('-capturada_at')

    @action(detail=False, methods=['get'])
    def download_zip(self, request):
        """
        Download photos as ZIP file.
        Query params: ?proyecto=ID or ?modulo=ID.
        Optional: ?grupo_bastidor=ID or ?grupo_bastidor=ID,ID.
        ZIP name uses the entity name; internal structure excludes the
        top-level folder (Windows "Extract All" creates it from the ZIP name).
        """
        import os
        import zipfile
        import io
        from django.conf import settings as django_settings
        from django.http import HttpResponse

        proyecto_id = request.query_params.get('proyecto')
        modulo_ids = self._get_modulo_ids(request)
        grupo_bastidor_ids = self._get_grupo_bastidor_ids(request)

        fotos = self.get_queryset()

        if not fotos.exists():
            return Response({'detail': 'No photos found'}, status=404)

        buffer = io.BytesIO()
        zip_entity_name = None
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            for foto in fotos:
                proyecto_nombre = foto.modulo.proyecto.nombre if foto.modulo.proyecto else 'sin_proyecto'
                modulo_nombre = foto.modulo.nombre
                grupo_bastidor = foto.modulo.grupo_bastidor
                if grupo_bastidor:
                    raiz = grupo_bastidor.raiz
                    grupo_nombre = raiz.nombre or f'Bastidor {raiz.indice:02d}'
                else:
                    grupo_nombre = 'sin_bastidor'
                filename = os.path.basename(foto.url)

                # Adapt folder structure to download scope.
                # The top-level entity name becomes the ZIP filename
                # (Windows "Extract All" creates a folder from the ZIP name).
                if grupo_bastidor_ids:
                    archive_path = f"{modulo_nombre}/{filename}"
                    if not zip_entity_name:
                        if len(grupo_bastidor_ids) == 1:
                            zip_entity_name = grupo_nombre
                        else:
                            zip_entity_name = f"{proyecto_nombre}_modulos"
                elif modulo_ids:
                    archive_path = filename if len(modulo_ids) == 1 else f"{modulo_nombre}/{filename}"
                    if not zip_entity_name:
                        zip_entity_name = modulo_nombre if len(modulo_ids) == 1 else f"{proyecto_nombre}_modulos"
                else:
                    archive_path = f"{modulo_nombre}/{filename}"
                    if not zip_entity_name:
                        zip_entity_name = proyecto_nombre

                # Resolve actual file on disk
                relative_path = foto.url.lstrip('/')
                if relative_path.startswith('media/'):
                    relative_path = relative_path[len('media/'):]
                file_path = os.path.join(django_settings.MEDIA_ROOT, relative_path)
                if os.path.exists(file_path):
                    zf.write(file_path, archive_path)

        buffer.seek(0)
        response = HttpResponse(buffer.read(), content_type='application/zip')
        dl_name = f'{zip_entity_name}.zip' if zip_entity_name else 'fotos.zip'

        response['Content-Disposition'] = f'attachment; filename="{dl_name}"'
        return response
