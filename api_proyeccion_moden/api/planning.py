"""Plan de fabricacion de cada ferralla: lo que exigen los montajes.

El objetivo no sale de lo que la ferralla esta haciendo ni de lo que Moden
cree que puede hacer, sino de los forjados que vienen. Los modulos tienen
que estar hechos el dia laborable anterior al montaje y cuentan los dias
laborables (lunes a viernes) menos los festivos del calendario; si para
llegar hay que doblar turno, eso lo decide la ferralla.

- Ritmo necesario por tramos: ordenados los forjados por montaje, el que
  mas aprieta (modulos acumulados hasta el entre los dias laborables hasta
  el) fija el ritmo hasta esa fecha; con los que quedan se repite desde ahi.
  Es el ritmo minimo que llega a todos los montajes, y siempre va bajando.
- Con ese ritmo se calcula cuando se fabrica cada forjado (uno detras de
  otro, por montaje) y la holgura que le queda hasta su ultimo dia.
- El objetivo de un periodo es la suma del ritmo de cada dia laborable.
"""
from datetime import date, datetime, time, timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .acopio import (
    almacen, camiones_por_dia_de, capacidades_de, modulos_dia_max_de, patio_al_montaje, plan_con_parcelas,
)

DAY_CODES = ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN')
# Dias de fabricacion: de lunes a viernes. Un turno de noche o un domingo
# son cosa de la ferralla; no cambian el objetivo.
DIAS_LABORABLES = DAY_CODES[:5]
_EPS = 1e-9


def production_day_count(start, end, days=DIAS_LABORABLES, festivos=frozenset()):
    """Working days in [start, end); the mounting day is for site assembly."""
    pesos = {day: n for day, n in days.items() if n} if isinstance(days, dict) else {day: 1 for day in days}
    span = max(0, (end - start).days)
    weeks, extra = divmod(span, 7)
    count = weeks * sum(pesos.values()) + sum(
        pesos.get(DAY_CODES[(start.weekday() + offset) % 7], 0)
        for offset in range(extra)
    )
    if festivos:
        count -= sum(
            pesos.get(DAY_CODES[dia.weekday()], 0) for dia in festivos
            if start <= dia < end
        )
    return count


def factory_production_days(project):
    """Dias en que se fabrica: de lunes a viernes (sin ferralla, ninguno)."""
    return [] if project.usuario_id is None else list(DIAS_LABORABLES)


def festivos_de(usuario_id):
    """Festivos que aplican a una ferralla: los de todas y los suyos.

    Sin ferralla (vista de todas), solo los de todas.
    """
    from .models import EventoCalendario

    filtro = Q(ferralla__isnull=True)
    if usuario_id is not None:
        filtro |= Q(ferralla_id=usuario_id)
    dias = set()
    rangos = EventoCalendario.objects.filter(
        filtro, tipo=EventoCalendario.Tipo.FESTIVO,
    ).values_list('inicio', 'fin')
    for inicio, fin in rangos:
        for offset in range(min((fin - inicio).days, 366) + 1):
            dias.add(inicio + timedelta(days=offset))
    return frozenset(dias)


def festivos_oficina():
    """Los festivos de todas las ferrallas tampoco los trabaja la oficina."""
    return festivos_de(None)


def es_laborable_oficina(dia, festivos):
    return dia.weekday() < 5 and dia not in festivos


def laborable_oficina_anterior(dia, festivos=None):
    """La oficina no trabaja fines de semana ni festivos: el dia laborable anterior."""
    festivos = festivos_oficina() if festivos is None else festivos
    while not es_laborable_oficina(dia, festivos):
        dia -= timedelta(days=1)
    return dia


def es_laborable(dia, festivos):
    return DAY_CODES[dia.weekday()] in DIAS_LABORABLES and dia not in festivos


def dias_laborables(desde, hasta, festivos):
    """Dias laborables de [desde, hasta)."""
    dia = desde
    while dia < hasta:
        if es_laborable(dia, festivos):
            yield dia
        dia += timedelta(days=1)


def tramos_de_ritmo(forjados, desde, festivos):
    """Ritmo necesario por tramos.

    ``forjados``: [(fecha_montaje, pendientes, clave)], solo con montaje
    posterior a ``desde`` y algun dia laborable por delante. Devuelve
    [{desde, hasta, dias, modulos, ritmo, claves}], de mayor a menor ritmo.
    """
    pendientes = sorted(forjados, key=lambda f: f[0])
    tramos = []
    inicio = desde
    while pendientes:
        mejor = None
        acumulado = 0
        for indice, (montaje, modulos, _clave) in enumerate(pendientes):
            acumulado += modulos
            dias = production_day_count(inicio, montaje, DIAS_LABORABLES, festivos)
            ritmo = acumulado / dias if dias else float('inf')
            # Con el mismo ritmo manda el montaje mas lejano: los de antes
            # llevan holgura.
            if mejor is None or ritmo >= mejor['ritmo'] - _EPS:
                mejor = {'indice': indice, 'ritmo': ritmo, 'modulos': acumulado, 'dias': dias, 'hasta': montaje}
        tramo = pendientes[:mejor['indice'] + 1]
        tramos.append({
            'desde': inicio,
            'hasta': mejor['hasta'],
            'dias': mejor['dias'],
            'modulos': mejor['modulos'],
            'ritmo': mejor['ritmo'],
            'claves': [clave for _m, _p, clave in tramo],
        })
        pendientes = pendientes[mejor['indice'] + 1:]
        inicio = mejor['hasta']
    return tramos


class _Produccion:
    """Modulos acumulados que exige el plan, dia laborable a dia laborable."""

    def __init__(self, tramos, festivos):
        self.dias = []       # dia laborable de cada posicion
        self.acumulado = []  # modulos exigidos hasta el final de ese dia
        self.ritmos = []
        total = 0.0
        for tramo in tramos:
            for dia in dias_laborables(tramo['desde'], tramo['hasta'], festivos):
                total += tramo['ritmo']
                self.dias.append(dia)
                self.acumulado.append(total)
                self.ritmos.append(tramo['ritmo'])

    def posicion(self, dia):
        for indice, candidato in enumerate(self.dias):
            if candidato >= dia:
                return indice
        return len(self.dias)

    def ritmo_de(self, dia):
        for candidato, ritmo in zip(self.dias, self.ritmos):
            if candidato == dia:
                return ritmo
        return 0.0

    def dia_en_que_llega(self, modulos):
        """Primer dia laborable en que el acumulado cubre ``modulos``."""
        for dia, acumulado in zip(self.dias, self.acumulado):
            if acumulado >= modulos - _EPS:
                return dia
        return self.dias[-1] if self.dias else None

    def dia_en_que_supera(self, modulos):
        """Primer dia laborable en que se fabrica algo por encima de ``modulos``."""
        for dia, acumulado in zip(self.dias, self.acumulado):
            if acumulado > modulos + _EPS:
                return dia
        return self.dias[-1] if self.dias else None

    def modulos_entre(self, posiciones, desde_modulo, hasta_modulo):
        """Parte de [desde_modulo, hasta_modulo) que cae en esas posiciones."""
        total = 0.0
        for posicion in posiciones:
            if posicion < 0 or posicion >= len(self.dias):
                continue
            bajo = self.acumulado[posicion - 1] if posicion else 0.0
            alto = self.acumulado[posicion]
            total += max(0.0, min(alto, hasta_modulo) - max(bajo, desde_modulo))
        return total


def _counts(project):
    total = getattr(project, '_modulos_count', None)
    done = getattr(project, '_modulos_completados', None)
    if total is None or done is None:
        counts = project.modulos.aggregate(
            total=Count('id'),
            done=Count('id', filter=Q(estado__in=['COMPLETADO', 'CERRADO'])),
        )
        total, done = counts['total'], counts['done']
    return total, done


def fecha_de_montaje(proyecto):
    """La que manda en el plan y el objetivo: la de montaje en obra que pone la
    ferralla y, mientras no la pone, la orientativa de ingenieria."""
    return getattr(proyecto, 'fecha_montaje_obra', None) or proyecto.fecha_montaje


def _base_demand(project, today, festivos):
    total, done = _counts(project)
    # Los modulos se suben por tandas: el ritmo se calcula sobre el total
    # previsto del proyecto cuando es mayor que lo ya subido.
    subidos = total
    previstos = project.modulos_previstos or 0
    total = max(total, previstos)
    remaining = max(0, total - done)
    date = fecha_de_montaje(project)
    # Sin ferralla no hay dias de fabricacion.
    days = production_day_count(today, date, DIAS_LABORABLES, festivos) if date and project.usuario_id is not None else None
    # Ritmo si el forjado se fabricara solo; el plan de la ferralla manda.
    daily = round(remaining / days, 1) if days else (0 if remaining == 0 else None)
    state = (
        'COMPLETADO' if remaining == 0 and total > 0 else
        'SIN_FERRALLA' if project.usuario_id is None else
        'SIN_FECHA' if date is None else
        'SIN_MODULOS' if total == 0 else
        'VENCIDO' if date <= today else
        'SIN_DIAS' if not days else 'PLANIFICADO'
    )
    return {
        'modulos_pendientes': remaining,
        'modulos_subidos': subidos,
        'modulos_previstos': project.modulos_previstos,
        'dias_disponibles': days,
        'modulos_por_dia': daily,
        'estado': state,
        'fecha_calculo': today.isoformat(),
        # La fecha con la que se planifica y si es solo la orientativa de ingenieria.
        'fecha_plan': date.isoformat() if date else None,
        'fecha_plan_orientativa': date is not None and not getattr(project, 'fecha_montaje_obra', None),
        'dias_produccion': list(DIAS_LABORABLES) if project.usuario_id is not None else [],
        # Plan de la ferralla (se rellena en plan_ferralla).
        'ritmo_ferralla': None,
        'tramo': None,
        'ritmo_tramo': None,
        'tramo_hasta': None,
        'cierra_tramo': False,
        'fabricacion_inicio': None,
        'fabricacion_fin': None,
        'ultimo_dia': None,
        'margen_dias': None,
        'modulos_hoy': 0,
        'modulos_semana': 0,
        # Lo mismo para toda la ferralla (la lista de proyectos lo ensena una vez).
        'tramos_ferralla': [],
        'manda_nombre': None,
        'cola_fuera_de_orden': [],
    }


def _serie(proyectos, filas):
    """Orden de fabricacion: por montaje y, el mismo dia, el forjado de abajo."""
    pendientes = [p for p in proyectos if filas[p.pk]['estado'] == 'PLANIFICADO']
    return sorted(pendientes, key=lambda p: (fecha_de_montaje(p), p.orden_planta, p.pk))


def _cola_fuera_de_orden(serie, usuario_id):
    """Forjados en la cola de una linea por delante de otro de esa misma
    cola que monta antes (cada linea lleva su propio orden)."""
    from .models import GrupoMesasProyecto

    por_pk = {p.pk: p for p in serie}
    colas = {}
    for grupo_id, proyecto_id in (
        GrupoMesasProyecto.objects.filter(proyecto__usuario_id=usuario_id)
        .order_by('grupo_mesas_id', 'orden', 'id')
        .values_list('grupo_mesas_id', 'proyecto_id')
    ):
        if proyecto_id in por_pk:
            colas.setdefault(grupo_id, []).append(por_pk[proyecto_id])
    fuera = set()
    for cola in colas.values():
        for indice, proyecto in enumerate(cola):
            if any(fecha_de_montaje(otro) < fecha_de_montaje(proyecto) for otro in cola[indice + 1:]):
                fuera.add(proyecto.nombre)
    return sorted(fuera)


def _redondeo(valor):
    return round(valor + _EPS, 1)


# Lo que pinta el patio en el plan (``plan_ferralla(patio=...)``). Sin decir
# nada, el plan de siempre: el minimo que ve la ferralla y el objetivo de
# Estadisticas; el patio y los camiones son cosa de la ferralla.
# Planificacion 1 de Moden: el plan de siempre y, aparte, lo que habria en el
# patio si cada forjado sale entero el dia antes de su montaje.
PATIO_AL_MONTAJE = 'al_montaje'
# Planificacion 2 de Moden: lo que cabe en el patio y los camiones de cada
# forjado cambian el plan (api/acopio.py).
PATIO_LIMITA = 'limita'


def plan_ferralla(usuario_id, today=None, override=None, con_fantasmas=False, patio=None):
    """Plan de fabricacion de todos los proyectos de una ferralla.

    ``override``: proyecto con cambios aun no guardados que sustituye a su
    copia en la base de datos. ``con_fantasmas``: tambien los proyectos
    fantasma (la planificacion de Moden); el plan de la ferralla, sin ellos.
    ``patio``: None, ``PATIO_AL_MONTAJE`` o ``PATIO_LIMITA`` (ver arriba).
    """
    today = today or timezone.localdate()
    proyectos = proyectos_del_plan(usuario_id, con_fantasmas)
    if override is not None:
        proyectos = [p for p in proyectos if p.pk != override.pk]
        if not override.archivado_at and (con_fantasmas or not override.fantasma):
            proyectos.append(override)
    if not proyectos:
        return {'ritmo': None, 'tramos': [], 'manda': None, 'objetivo_hoy': 0, 'objetivo_semana': 0,
                'cola_fuera_de_orden': [], 'trabaja_hoy': False, 'proyectos': {}, 'acopio': None,
                'envios': {}, 'camiones_por_dia': None,
                'sobrecargas': [], 'no_llegan': []}

    festivos = festivos_de(usuario_id)
    filas = {p.pk: _base_demand(p, today, festivos) for p in proyectos}
    serie = _serie(proyectos, filas)
    forjados = [(fecha_de_montaje(p), filas[p.pk]['modulos_pendientes'], p.pk) for p in serie]
    info = acopio = rangos = tramos = None
    if patio == PATIO_LIMITA:
        capacidades = capacidades_de(usuario_id)
        # Lo hecho y lo que ocupa cada forjado (api/acopio.py); sus camiones ya no cuentan.
        info = almacen_de(proyectos, festivos, today, usuario_id)
        if capacidades:
            # Lo de cada edificio espera en su parcela y lo que no cabe, en el
            # patio, hasta el montaje de su forjado, que se lo lleva entero.
            tramos, acopio, rangos = plan_con_parcelas(
                forjados, info, _consumos(proyectos), {p.pk: p.edificio_id for p in proyectos},
                _parcelas(proyectos), today, festivos, capacidades, maximo=modulos_dia_max_de(usuario_id),
            )
    if tramos is None:
        tramos = tramos_de_ritmo(forjados, today, festivos)
    if rangos is None:
        # Uno detras de otro, en el orden de los tramos.
        rangos, acumulado = {}, 0.0
        for tramo in tramos:
            for clave in tramo['claves']:
                pendientes = filas[clave]['modulos_pendientes']
                rangos[clave] = [(acumulado, acumulado + pendientes)]
                acumulado += pendientes
    produccion = _Produccion(tramos, festivos)
    if patio == PATIO_AL_MONTAJE:
        # Lo que se va acopiando con este plan, sin que cambie nada.
        info = almacen_de(proyectos, festivos, today, usuario_id)
        en_orden = [(clave, filas[clave]['modulos_pendientes']) for tramo in tramos for clave in tramo['claves']]
        acopio = patio_al_montaje(info, en_orden, produccion.dias, produccion.acumulado, today)
    hoy_trabaja = es_laborable(today, festivos)
    hoy = [pos for pos, dia in enumerate(produccion.dias) if dia == today]
    semana = [pos for pos, dia in enumerate(produccion.dias) if today < dia <= today + timedelta(days=7)]
    montajes = {p.pk: fecha_de_montaje(p) for p in serie}

    for indice, tramo in enumerate(tramos):
        for clave in tramo['claves']:
            fila = filas[clave]
            pendientes = fila['modulos_pendientes']
            # Sus modulos en lo que se va fabricando: seguidos o, si sus
            # camiones salen entre los de otros forjados, a trozos.
            partes = rangos[clave]
            inicio_modulo, fin_modulo = partes[0][0], partes[-1][1]

            def entre(posiciones):
                return sum(produccion.modulos_entre(posiciones, desde, hasta) for desde, hasta in partes)

            # Dias laborables hasta el montaje: el ultimo es el plazo real.
            propios = list(dias_laborables(today, montajes[clave], festivos))
            fin = produccion.dia_en_que_llega(fin_modulo) or today
            # Hoy y la semana no pueden sumar mas que lo pendiente (medios modulos).
            hoy_modulos = min(pendientes, round(entre(hoy)))
            fila.update({
                'tramo': indice,
                'ritmo_tramo': _redondeo(tramo['ritmo']),
                'tramo_hasta': tramo['hasta'].isoformat(),
                # Con el patio lleno el tramo no lo cierra ningun montaje.
                'cierra_tramo': clave == tramo['claves'][-1] and tramo.get('motivo', 'montaje') == 'montaje',
                'fabricacion_inicio': (produccion.dia_en_que_supera(inicio_modulo) or today).isoformat(),
                'fabricacion_fin': fin.isoformat(),
                'ultimo_dia': propios[-1].isoformat() if propios else None,
                # Holgura: dias laborables entre terminarlo y su plazo.
                'margen_dias': max(0, len(propios) - 1 - produccion.posicion(fin)) if propios else 0,
                'modulos_hoy': hoy_modulos,
                'modulos_semana': min(pendientes - hoy_modulos, round(entre(semana))),
            })

    ritmo = _redondeo(tramos[0]['ritmo']) if tramos else None
    # Lo marca el montaje que cierra el primer tramo; con el patio lleno, ninguno.
    manda = tramos[0]['claves'][-1] if tramos and tramos[0]['claves'] and tramos[0].get('motivo', 'montaje') == 'montaje' else None
    manda_nombre = next((p.nombre for p in serie if p.pk == manda), None)
    cola_fuera_de_orden = _cola_fuera_de_orden(serie, usuario_id)
    resumen_tramos = [{
        'desde': t['desde'].isoformat(), 'hasta': t['hasta'].isoformat(), 'dias': t['dias'],
        'modulos': t['modulos'], 'ritmo': _redondeo(t['ritmo']), 'proyectos': t['claves'],
        'motivo': t.get('motivo', 'montaje'),
    } for t in tramos]
    for fila in filas.values():
        fila.update({
            'ritmo_ferralla': ritmo,
            'tramos_ferralla': [{'hasta': t['hasta'], 'ritmo': t['ritmo'], 'motivo': t['motivo']} for t in resumen_tramos],
            'manda_nombre': manda_nombre,
            'cola_fuera_de_orden': cola_fuera_de_orden,
        })
    return {
        'ritmo': ritmo,
        'tramos': resumen_tramos,
        'manda': manda,
        'manda_nombre': manda_nombre,
        'objetivo_hoy': _redondeo(produccion.ritmo_de(today)) if hoy_trabaja else 0,
        'objetivo_semana': _redondeo(sum(produccion.ritmos[pos] for pos in semana)),
        'cola_fuera_de_orden': cola_fuera_de_orden,
        'trabaja_hoy': hoy_trabaja,
        'proyectos': filas,
        # Lo que hay en el patio cada dia (api/acopio.py): con PATIO_LIMITA,
        # solo si hay capacidad (y en cada parcela); con PATIO_AL_MONTAJE, siempre.
        'acopio': acopio,
        # Los camiones ya no cambian el plan: se ven en la ficha de cada forjado.
        'envios': {},
        'camiones_por_dia': None,
        'sobrecargas': [],
        # Con el patio y lo que fabrica como mucho al dia, lo que no llega a su montaje.
        'no_llegan': _no_llegan(acopio, serie),
    }


def _consumos(proyectos):
    """{pk: dia en que su montaje se lleva sus modulos}: el de montaje o, si ya
    se monto, ese dia; sin fecha, None."""
    consumos = {}
    for proyecto in proyectos:
        montado = getattr(proyecto, 'montaje_realizado_at', None)
        consumos[proyecto.pk] = timezone.localtime(montado).date() if montado else fecha_de_montaje(proyecto)
    return consumos


def _parcelas(proyectos):
    """{edificio: bastidores de su parcela} de los edificios de estos forjados."""
    from .models import Edificio

    ids = {p.edificio_id for p in proyectos if p.edificio_id}
    return dict(
        Edificio.objects.filter(pk__in=ids, parcela_bastidores__isnull=False).values_list('pk', 'parcela_bastidores')
    )


def _no_llegan(acopio, serie):
    """[{proyecto, nombre, montaje, fecha, faltan}] por su primer camion que no llega."""
    if acopio is None or not acopio.no_llegan:
        return []
    proyectos = {p.pk: p for p in serie}
    filas = []
    for clave, dato in acopio.no_llegan.items():
        proyecto = proyectos.get(clave)
        if proyecto is None:
            continue
        montaje = fecha_de_montaje(proyecto)
        filas.append({
            'proyecto': clave, 'nombre': proyecto.nombre, 'fantasma': proyecto.fantasma,
            'montaje': montaje.isoformat() if montaje else None,
            'fecha': dato['fecha'].isoformat(), 'faltan': round(dato['faltan']),
        })
    return sorted(filas, key=lambda f: (f['fecha'], f['nombre']))


def proyectos_del_plan(usuario_id, con_fantasmas=False):
    """Los proyectos de una ferralla que entran en su plan, anotados: los
    archivados ya no se fabrican; los fantasma, solo en el de Moden y no los
    que Moden ha apartado de la planificacion (el ojo)."""
    from .models import Proyecto

    proyectos = Proyecto.objects.filter(usuario_id=usuario_id, archivado_at__isnull=True)
    if not con_fantasmas:
        proyectos = proyectos.filter(fantasma=False)
    else:
        proyectos = proyectos.exclude(fantasma=True, oculto_planificacion=True)
    return list(annotated_projects(proyectos))


def almacen_de(proyectos, festivos, today, usuario_id):
    """``acopio.almacen`` de unos proyectos anotados, con los camiones al dia de su ferralla."""
    cuentas = {p.pk: _counts(p) for p in proyectos}
    return almacen(
        proyectos,
        subidos={pk: total for pk, (total, _hechos) in cuentas.items()},
        hechos={pk: hechos for pk, (_total, hechos) in cuentas.items()},
        totales={p.pk: max(cuentas[p.pk][0], p.modulos_previstos or 0) for p in proyectos},
        festivos=festivos, desde=today, por_dia=camiones_por_dia_de(usuario_id),
    )


def project_demand(project, today=None, plan=None):
    today = today or timezone.localdate()
    if getattr(project, 'archivado_at', None):
        demanda = _base_demand(project, today, frozenset())
        demanda['estado'] = 'ARCHIVADO'
        return demanda
    if project.usuario_id is None:
        return _base_demand(project, today, frozenset())
    if plan is None or project.pk not in plan['proyectos']:
        # Un fantasma se planifica con los demas fantasmas de su ferralla.
        plan = plan_ferralla(project.usuario_id, today, override=project, con_fantasmas=project.fantasma)
    return plan['proyectos'][project.pk]


def annotated_projects(queryset):
    return queryset.select_related('usuario__profile').annotate(
        _modulos_count=Count('modulos', distinct=True),
        _modulos_completados=Count('modulos', distinct=True, filter=Q(
            modulos__estado__in=['COMPLETADO', 'CERRADO'],
        )),
    )


def demand_summary(projects, today=None):
    today = today or timezone.localdate()
    planes = {}
    rows = []
    for p in projects:
        plan = None
        if p.usuario_id is not None:
            plan = planes.get(p.usuario_id)
            if plan is None:
                plan = planes[p.usuario_id] = plan_ferralla(p.usuario_id, today)
        rows.append({'id': p.id, 'nombre': p.nombre, 'fecha_montaje': p.fecha_montaje,
                     **project_demand(p, today, plan)})
    return {
        # Ritmo necesario de cada ferralla (el tramo en curso), no la suma de sus proyectos.
        'modulos_por_dia': _redondeo(sum(plan['ritmo'] or 0 for plan in planes.values())),
        'modulos_hoy': _redondeo(sum(plan['objetivo_hoy'] for plan in planes.values())),
        'sin_planificar': sum(r['estado'] in ('SIN_FECHA', 'SIN_MODULOS', 'SIN_FERRALLA') for r in rows),
        'urgentes': sum(r['estado'] in ('VENCIDO', 'SIN_DIAS') for r in rows),
        'cola_fuera_de_orden': sorted(set(n for plan in planes.values() for n in plan['cola_fuera_de_orden'])),
        'proyectos': rows,
    }


def period_target_summary(projects, start, end):
    """Objetivo de un periodo con los montajes de hoy y los pendientes a su inicio.

    Desde el primer dia del periodo, los tramos de ritmo necesario de cada
    ferralla; el objetivo de cada dia laborable es el ritmo de su tramo y el
    del periodo, la suma. El de los proyectos elegidos es lo que la serie
    (por montaje) les fabrica dentro del periodo.

    Lo terminado desde la medianoche del inicio sigue contando como
    pendiente, asi fabricar no baja el objetivo. Es un objetivo recalculado,
    no una foto guardada del plan.
    """
    from .models import Proyecto

    start_at = timezone.make_aware(datetime.combine(start, time.min))
    done_before = Q(modulos__completado_at__lt=start_at) | Q(
        modulos__estado__in=['COMPLETADO', 'CERRADO'],
        modulos__completado_at__isnull=True,
    )
    selected = set(projects.values_list('id', flat=True))
    # Los que se quedan fuera, con el motivo, para que la pantalla diga cuales.
    sin_objetivo = [
        {'id': pk, 'nombre': nombre, 'motivo': 'SIN_FERRALLA', 'fecha': None}
        for pk, nombre in projects.filter(usuario__isnull=True).values_list('id', 'nombre')
    ]
    factories = set(
        projects.filter(usuario__isnull=False).values_list('usuario_id', flat=True)
    )
    target = 0.0
    por_dia = {}
    for factory_id in factories:
        factory_projects = list(
            Proyecto.objects.filter(usuario_id=factory_id, archivado_at__isnull=True, fantasma=False)
            .annotate(
                _period_total=Count('modulos', distinct=True),
                _period_done_before=Count('modulos', distinct=True, filter=done_before),
            )
        )
        festivos = festivos_de(factory_id)
        forjados = []
        for project in factory_projects:
            total = max(project._period_total, project.modulos_previstos or 0)
            if total == 0:
                if project.pk in selected:
                    sin_objetivo.append({'id': project.pk, 'nombre': project.nombre,
                                         'motivo': 'SIN_MODULOS', 'fecha': None})
                continue
            remaining = max(0, total - project._period_done_before)
            if not remaining:
                continue
            deadline = fecha_de_montaje(project)
            if not deadline or not production_day_count(start, deadline, DIAS_LABORABLES, festivos):
                if project.pk in selected:
                    # PASADA: el montaje es anterior al periodo; SIN_DIAS: no
                    # queda un dia laborable antes (se monta el primer dia).
                    motivo = 'SIN_FECHA' if not deadline else ('PASADA' if deadline < start else 'SIN_DIAS')
                    sin_objetivo.append({'id': project.pk, 'nombre': project.nombre, 'motivo': motivo,
                                         'fecha': deadline.isoformat() if deadline else None})
                continue
            forjados.append((deadline, remaining, project.pk, project.orden_planta))
        if not forjados:
            continue
        forjados.sort(key=lambda f: (f[0], f[3], f[2]))
        # El plan de siempre, como el minimo que ve la ferralla (sin el patio).
        tramos = tramos_de_ritmo([(f[0], f[1], f[2]) for f in forjados], start, festivos)
        produccion = _Produccion(tramos, festivos)
        posiciones = [pos for pos, dia in enumerate(produccion.dias) if start <= dia <= end]
        for pos in posiciones:
            dia = produccion.dias[pos].isoformat()
            por_dia[dia] = por_dia.get(dia, 0.0) + produccion.ritmos[pos]
        acumulado = 0.0
        for deadline, remaining, pk, _orden in forjados:
            if pk in selected:
                target += produccion.modulos_entre(posiciones, acumulado, acumulado + remaining)
            acumulado += remaining
    unknown = len(sin_objetivo)
    return {
        'modulos_esperados': int(round(target + _EPS)) if target or not unknown else None,
        'proyectos_sin_objetivo': unknown,
        'sin_objetivo': sorted(sin_objetivo, key=lambda p: (p['nombre'] or '', p['id'])),
        'fecha_referencia': start.isoformat(),
        'por_dia': {dia: _redondeo(valor) for dia, valor in sorted(por_dia.items())},
    }
