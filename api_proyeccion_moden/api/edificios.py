"""Edificios: agrupan los forjados (proyectos) de un mismo bloque de obra.

Cada forjado sigue siendo un proyecto para todo lo de fabrica (bastidores,
colas, mesas, lista de control...). El edificio solo agrupa, ordena de
abajo arriba y suma sus estadisticas. Un edificio es de una sola ferralla.

Los nombres de los proyectos siguen la convencion de la oficina:
``OBRA[_B<bloque>]_P<planta>``, con planta ``S1``/``S2`` (sotano), ``SS``
(semisotano), ``B`` (baja), ``M`` (entreplanta), ``C`` (cubierta) o un
numero. Cada bloque es un edificio distinto: ``RIPAGAINA108_BH_P02`` va al
edificio ``RIPAGAINA108_BH``, planta 2.

Editor de edificios (``/api/edificios/<id>/plantas/`` y ``con-plantas``): la
oficina da el nombre, la fecha de inicio y las plantas, cada una con sus
metros cuadrados y sus pastillas (juntas de dilatacion: cada pastilla se
hormigona otro dia y es un forjado aparte). Las fechas se guardan en cada
forjado, pero se editan como dias laborables entre una y otra sumados a la
fecha de inicio: al mover el inicio se mueve todo igual. Los modulos de lo
que esta en estudio se estiman por la superficie (``METROS_POR_MODULO``).
"""
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from .models import Edificio, PlantaTipo, Proyecto, etiqueta_planta, orden_planta

# Superficie media de un modulo: con ella se estiman los modulos de un forjado.
METROS_POR_MODULO = 8.5
# Por defecto, una planta por semana y las pastillas de una planta cada 3 dias
# (laborables de la ferralla: es aproximado, hay obras que trabajan sabados).
DIAS_ENTRE_PLANTAS = 5
DIAS_ENTRE_PASTILLAS = 3
MAX_PLANTAS = 200
MAX_PASTILLAS = 20
MAX_DIAS = 250

_NOMBRE = re.compile(
    r'^(?P<obra>.+?)(?:_B(?P<bloque>[A-Za-z0-9]{1,4}))?'
    r'_(?:P(?P<planta>SS|S\d{1,2}|B|M\d{0,2}|C\d{0,2}|\d{1,3})|(?P<arriba>CUB|CAS)(?P<arriba_n>\d{0,2}))$',
    re.IGNORECASE,
)


def leer_nombre(nombre):
    """(edificio, planta_tipo, planta_numero) a partir del nombre, o None."""
    m = _NOMBRE.match((nombre or '').strip())
    if not m:
        return None
    obra, bloque = m.group('obra'), m.group('bloque')
    edificio = f'{obra}_B{bloque.upper()}' if bloque else obra
    if m.group('arriba'):
        # _CUB y _CAS: como suelen nombrar la cubierta y el caseton.
        tipo = PlantaTipo.CUBIERTA if m.group('arriba').upper() == 'CUB' else PlantaTipo.CASETON
        return edificio, tipo, int(m.group('arriba_n')) if m.group('arriba_n') else None
    planta = m.group('planta').upper()
    if planta == 'SS':
        return edificio, PlantaTipo.SEMISOTANO, None
    if planta.startswith('S'):
        return edificio, PlantaTipo.SOTANO, int(planta[1:])
    if planta == 'B':
        return edificio, PlantaTipo.BAJA, None
    if planta.startswith('M'):
        return edificio, PlantaTipo.ENTREPLANTA, int(planta[1:]) if planta[1:] else None
    if planta.startswith('C'):
        return edificio, PlantaTipo.CUBIERTA, int(planta[1:]) if planta[1:] else None
    return edificio, PlantaTipo.PLANTA, int(planta)


def asignar_por_nombre(proyecto):
    """Edificio y planta deducidos del nombre si aun no los tiene.

    Lo puesto a mano no se toca. Crea el edificio de su ferralla si no
    existe. Devuelve True si ha cambiado algo.
    """
    datos = leer_nombre(proyecto.nombre)
    if datos is None or proyecto.usuario_id is None:
        return False
    nombre_edificio, tipo, numero = datos
    cambios = []
    if proyecto.edificio_id is None:
        edificio, _ = Edificio.objects.get_or_create(usuario_id=proyecto.usuario_id, nombre=nombre_edificio)
        proyecto.edificio = edificio
        cambios.append('edificio')
    if not proyecto.planta_tipo:
        proyecto.planta_tipo = tipo
        proyecto.planta_numero = numero
        cambios += ['planta_tipo', 'planta_numero']
    if cambios:
        proyecto.save(update_fields=cambios)
    return bool(cambios)


def ajustar_a_ferralla(proyecto):
    """Si el proyecto cambia de ferralla, sale del edificio de la anterior
    (un edificio es de una sola ferralla) y se busca el suyo por el nombre."""
    if proyecto.edificio_id and proyecto.edificio.usuario_id != proyecto.usuario_id:
        proyecto.edificio = None
        proyecto.save(update_fields=['edificio'])
    asignar_por_nombre(proyecto)


def sumar_laborables(dia, dias, festivos):
    """El dia que cae ``dias`` laborables despues de ``dia`` (0: el mismo)."""
    from .planning import es_laborable

    for _ in range(dias):
        dia += timedelta(days=1)
        while not es_laborable(dia, festivos):
            dia += timedelta(days=1)
    return dia


def laborables_entre(antes, despues, festivos):
    """Dias laborables de (antes, despues]: lo que hay que sumar a ``antes``."""
    from .planning import es_laborable

    if antes is None or despues is None or despues <= antes:
        return 0
    return sum(1 for n in range(1, (despues - antes).days + 1) if es_laborable(antes + timedelta(days=n), festivos))


def modulos_estimados(metros):
    """Modulos de un forjado por su superficie; None sin superficie."""
    if not metros:
        return None
    return max(1, round(float(metros) / METROS_POR_MODULO))


# Nombres de edificio, codigos de planta y pastillas: letras, numeros, _, - y .
# (sin espacios), porque de ellos salen los nombres de los proyectos.
NOMBRE_VALIDO = re.compile(r'[\w.-]+')
# Plantas que llevan numero (como en la ficha del proyecto); sotanos y plantas, siempre.
CON_NUMERO = {PlantaTipo.SOTANO, PlantaTipo.ENTREPLANTA, PlantaTipo.PLANTA, PlantaTipo.CUBIERTA, PlantaTipo.CASETON}
NUMERO_OBLIGADO = {PlantaTipo.SOTANO, PlantaTipo.PLANTA}
MEDIDAS = ('metros', 'modulos')


def codigo_por_defecto(tipo, numero):
    """Lo que pone la planta en el nombre de sus proyectos, con la convencion de
    la oficina (_P3, _PB, _PS1, _PSS, _PM1, _CUB, _CAS)."""
    n = '' if numero is None else str(numero)
    return {
        PlantaTipo.SOTANO: f'PS{n}', PlantaTipo.SEMISOTANO: 'PSS', PlantaTipo.BAJA: 'PB',
        PlantaTipo.ENTREPLANTA: f'PM{n}', PlantaTipo.PLANTA: f'P{n}', PlantaTipo.CUBIERTA: f'CUB{n}',
        PlantaTipo.CASETON: f'CAS{n}',
    }.get(tipo, 'P')


def nombre_forjado(edificio, codigo, pastilla, varias):
    """EDIFICIO_P3, o EDIFICIO_P3_1 si la planta tiene varias pastillas."""
    nombre = f'{edificio}_{codigo}'
    return f'{nombre}_{pastilla}' if varias else nombre


def _codigo_de(proyecto, edificio, varias):
    """El codigo de la planta sacado del nombre de su proyecto (lo que va
    entre EDIFICIO_ y _pastilla); si no se puede, el de por defecto."""
    prefijo = f'{edificio}_'
    if proyecto.nombre.startswith(prefijo):
        resto = proyecto.nombre[len(prefijo):]
        if varias and proyecto.pastilla and resto.endswith(f'_{proyecto.pastilla}'):
            resto = resto[:-len(proyecto.pastilla) - 1]
        if resto and NOMBRE_VALIDO.fullmatch(resto):
            return resto
    return codigo_por_defecto(proyecto.planta_tipo, proyecto.planta_numero)


def nombre_planta(tipo, numero):
    """Planta 3, Planta baja, Sotano 1... como se lee en el editor."""
    if not tipo:
        return 'Sin planta'
    texto = PlantaTipo(tipo).label
    return f'{texto} {numero}' if numero is not None and tipo != PlantaTipo.BAJA else texto


def plantas_del_edificio(edificio):
    """El edificio como lo ve el editor: sus plantas de abajo arriba, cada una
    con sus pastillas (forjados) y los dias laborables desde la anterior."""
    from .planning import festivos_de

    festivos = festivos_de(edificio.usuario_id)
    forjados = sorted(
        edificio.forjados.annotate(_modulos=Count('modulos')),
        key=lambda p: (orden_planta(p.planta_tipo, p.planta_numero), p.pastilla_orden, p.nombre),
    )
    plantas, por_clave = [], {}
    for proyecto in forjados:
        clave = (proyecto.planta_tipo, proyecto.planta_numero) if proyecto.planta_tipo else ('', proyecto.pk)
        planta = por_clave.get(clave)
        if planta is None:
            planta = por_clave[clave] = {
                'tipo': proyecto.planta_tipo or None,
                'numero': proyecto.planta_numero if proyecto.planta_tipo else None,
                'etiqueta': etiqueta_planta(proyecto.planta_tipo, proyecto.planta_numero) or proyecto.nombre,
                'nombre': nombre_planta(proyecto.planta_tipo, proyecto.planta_numero),
                'metros': None, 'dias': 0, 'pastillas': [],
            }
            plantas.append(planta)
        if proyecto.metros_cuadrados is not None:
            planta['metros'] = float(planta['metros'] or 0) + float(proyecto.metros_cuadrados)
        planta['pastillas'].append({
            'id': proyecto.pk,
            'nombre': proyecto.pastilla or str(len(planta['pastillas']) + 1),
            'proyecto': proyecto.nombre,
            '_proyecto': proyecto,
            'dias': 0,
            'metros': float(proyecto.metros_cuadrados) if proyecto.metros_cuadrados is not None else None,
            'fecha': proyecto.fecha_montaje.isoformat() if proyecto.fecha_montaje else None,
            # La que ha puesto la ferralla, si la hay: manda sobre la nuestra.
            'fecha_ferralla': proyecto.fecha_montaje_obra.isoformat() if proyecto.fecha_montaje_obra else None,
            'modulos': max(proyecto._modulos, proyecto.modulos_previstos or 0),
            'modulos_subidos': proyecto._modulos,
            'en_estudio': proyecto.fantasma,
        })
    # Los dias de cada planta (desde la primera pastilla de la anterior) y de
    # cada pastilla (desde la anterior de su planta), por las fechas guardadas.
    anterior = None
    for indice, planta in enumerate(plantas):
        fechas = [date.fromisoformat(p['fecha']) if p['fecha'] else None for p in planta['pastillas']]
        if indice:
            planta['dias'] = laborables_entre(anterior, fechas[0], festivos) if anterior and fechas[0] else DIAS_ENTRE_PLANTAS
        for j in range(1, len(fechas)):
            planta['pastillas'][j]['dias'] = (
                laborables_entre(fechas[j - 1], fechas[j], festivos) if fechas[j - 1] and fechas[j] else DIAS_ENTRE_PASTILLAS
            )
        anterior = fechas[0] or anterior
        if planta['metros'] is not None:
            planta['metros'] = round(planta['metros'], 2)
        # El codigo, del nombre del proyecto de su primera pastilla.
        primera = planta['pastillas'][0]['_proyecto']
        planta['codigo'] = (
            _codigo_de(primera, edificio.nombre, len(planta['pastillas']) > 1) if planta['tipo'] else primera.nombre
        )
        for pastilla in planta['pastillas']:
            del pastilla['_proyecto']
    inicio = next((p['pastillas'][0]['fecha'] for p in plantas if p['pastillas'][0]['fecha']), None)
    con_metros = any(p['metros'] is not None for planta in plantas for p in planta['pastillas'])
    return {
        'id': edificio.pk,
        'nombre': edificio.nombre,
        'usuario': edificio.usuario_id,
        'parcela_bastidores': edificio.parcela_bastidores,
        'fecha_inicio': plantas[0]['pastillas'][0]['fecha'] if plantas and plantas[0]['pastillas'][0]['fecha'] else inicio,
        # Sin forjados enviados a la ferralla: se puede borrar entero.
        'en_estudio': all(p['en_estudio'] for planta in plantas for p in planta['pastillas']),
        # Se dio por superficie o por modulos (sin superficie guardada, por modulos).
        'medida': 'metros' if con_metros or not plantas else 'modulos',
        'plantas': plantas,
        'metros_por_modulo': METROS_POR_MODULO,
    }


class PlanoEdificioError(Exception):
    """Lo que no se puede guardar del editor, con el texto para la oficina."""


def _entero(valor, nombre, minimo, maximo):
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        raise PlanoEdificioError(f'{nombre}: tiene que ser un número.')
    if not minimo <= numero <= maximo:
        raise PlanoEdificioError(f'{nombre}: de {minimo} a {maximo}.')
    return numero


def _metros(valor, donde):
    if valor in (None, ''):
        return None
    try:
        metros = Decimal(str(valor))
    except InvalidOperation:
        raise PlanoEdificioError(f'{donde}: los metros cuadrados son un número.')
    if metros < 0 or metros > Decimal('9999999'):
        raise PlanoEdificioError(f'{donde}: los metros cuadrados no pueden ser negativos.')
    return metros


def _leer_plantas(datos):
    """Las plantas del editor, comprobadas: [{tipo, numero, codigo, dias,
    pastillas: [{id, nombre, dias, metros, modulos}]}]. Los metros o modulos van
    por pastilla (una planta sin pastillas tiene una); si solo vienen los de la
    planta, se reparten a partes iguales."""
    plantas = datos.get('plantas')
    if not isinstance(plantas, list) or len(plantas) > MAX_PLANTAS:
        raise PlanoEdificioError(f'Envía las plantas (como mucho {MAX_PLANTAS}).')
    limpias, claves, codigos = [], set(), set()
    for indice, planta in enumerate(plantas):
        if not isinstance(planta, dict):
            raise PlanoEdificioError('Cada planta va con sus datos.')
        tipo = planta.get('tipo') or PlantaTipo.PLANTA
        if tipo not in PlantaTipo.values:
            raise PlanoEdificioError(f'Tipo de planta desconocido: {tipo}.')
        numero = planta.get('numero')
        numero = None if numero in (None, '') or tipo not in CON_NUMERO else _entero(numero, 'El número de planta', 0, 999)
        etiqueta = nombre_planta(tipo, numero)
        if numero is None and tipo in NUMERO_OBLIGADO:
            raise PlanoEdificioError(f'{etiqueta}: falta su número.')
        if (tipo, numero) in claves:
            raise PlanoEdificioError(f'{etiqueta} está dos veces.')
        claves.add((tipo, numero))
        codigo = str(planta.get('codigo') or '').strip() or codigo_por_defecto(tipo, numero)
        if len(codigo) > 30 or not NOMBRE_VALIDO.fullmatch(codigo):
            raise PlanoEdificioError(f'{etiqueta}: el código va sin espacios (letras, números, _, - o ., hasta 30).')
        if codigo.upper() in codigos:
            raise PlanoEdificioError(f'Dos plantas usan el código {codigo}.')
        codigos.add(codigo.upper())
        dias = _entero(planta.get('dias', 0) or 0, f'{etiqueta}, días desde la anterior', 0, MAX_DIAS) if indice else 0
        pastillas = planta.get('pastillas')
        if not isinstance(pastillas, list) or not 1 <= len(pastillas) <= MAX_PASTILLAS:
            raise PlanoEdificioError(f'{etiqueta}: de 1 a {MAX_PASTILLAS} pastillas.')
        de_la_planta = _metros(planta.get('metros'), etiqueta)
        nombres, lista = set(), []
        for j, pastilla in enumerate(pastillas):
            pastilla = pastilla or {}
            nombre = str(pastilla.get('nombre') or '').strip()
            if not nombre or len(nombre) > 20 or not NOMBRE_VALIDO.fullmatch(nombre):
                raise PlanoEdificioError(f'{etiqueta}: el nombre de la pastilla {j + 1} va sin espacios (letras, números, _, - o ., hasta 20).')
            if nombre.upper() in nombres:
                raise PlanoEdificioError(f'{etiqueta}: dos pastillas se llaman {nombre}.')
            nombres.add(nombre.upper())
            pk = pastilla.get('id')
            modulos = pastilla.get('modulos')
            lista.append({
                'id': int(pk) if pk not in (None, '') else None,
                'nombre': nombre,
                'dias': _entero(pastilla.get('dias', 0) or 0, f'{etiqueta}, pastilla {nombre}', 0, MAX_DIAS) if j else 0,
                'metros': _metros(pastilla.get('metros'), f'{etiqueta}, pastilla {nombre}'),
                'modulos': None if modulos in (None, '') else _entero(modulos, f'{etiqueta}, módulos de la pastilla {nombre}', 0, 100000),
            })
        if de_la_planta is not None and all(p['metros'] is None for p in lista):
            for pastilla in lista:
                pastilla['metros'] = de_la_planta / len(lista)
        limpias.append({'tipo': tipo, 'numero': numero, 'codigo': codigo, 'dias': dias, 'pastillas': lista})
    return limpias


def guardar_plantas(edificio, datos, en_estudio):
    """Crea, cambia y quita los forjados del edificio segun el editor.

    Lo que esta en estudio se cambia entero (nombre, fecha, planta, modulos
    estimados). De lo que ya esta en la ferralla solo la fecha orientativa de
    Moden, la pastilla y la superficie: su nombre y sus modulos no se tocan, y
    no se quita desde aqui. Los forjados nuevos nacen en estudio o, si
    ``en_estudio`` es False, pendientes de que la ferralla los acepte.
    """
    from .office import recalcular_fechas_checklist, sembrar_checklist
    from .planning import festivos_de

    plantas = _leer_plantas(datos)
    # Lo que estima los modulos de lo que esta en estudio: la superficie o los modulos que ya se saben.
    medida = datos.get('medida') if datos.get('medida') in MEDIDAS else 'metros'
    inicio = datos.get('fecha_inicio')
    if plantas:
        try:
            inicio = date.fromisoformat(str(inicio))
        except ValueError:
            raise PlanoEdificioError('Indica la fecha de inicio.')
    festivos = festivos_de(edificio.usuario_id)
    actuales = {p.pk: p for p in edificio.forjados.all()}
    pedidos = {p['id'] for planta in plantas for p in planta['pastillas'] if p['id'] is not None}
    ajenos = pedidos - set(actuales)
    if ajenos:
        raise PlanoEdificioError('Algún forjado no es de este edificio.')
    quitar = [p for pk, p in actuales.items() if pk not in pedidos]
    reales = [p.nombre for p in quitar if not p.fantasma]
    if reales:
        raise PlanoEdificioError(f'{", ".join(sorted(reales))} ya está en la ferralla: no se quita desde aquí.')

    nuevos, fechas_cambiadas = [], []
    desfase = 0
    for indice, planta in enumerate(plantas):
        desfase += planta['dias']
        propio = desfase
        varias = len(planta['pastillas']) > 1
        for orden, pastilla in enumerate(planta['pastillas'], start=1):
            propio += pastilla['dias']
            fecha = sumar_laborables(inicio, propio, festivos)
            nombre = nombre_forjado(edificio.nombre, planta['codigo'], pastilla['nombre'], varias)
            metros = pastilla['metros']
            proyecto = actuales.get(pastilla['id']) if pastilla['id'] is not None else None
            if proyecto is None:
                proyecto = Proyecto(
                    usuario_id=edificio.usuario_id, edificio=edificio, fantasma=en_estudio,
                )
                nuevos.append(proyecto)
            if proyecto.pk is None or proyecto.fantasma:
                proyecto.nombre = nombre
                proyecto.planta_tipo = planta['tipo']
                proyecto.planta_numero = planta['numero']
                if medida == 'modulos' and pastilla['modulos'] is not None:
                    proyecto.modulos_previstos = pastilla['modulos'] or None
                elif medida == 'metros' and metros is not None:
                    proyecto.modulos_previstos = modulos_estimados(metros)
            if proyecto.pk is not None and proyecto.fecha_montaje != fecha:
                fechas_cambiadas.append(proyecto)
            proyecto.fecha_montaje = fecha
            proyecto.pastilla = pastilla['nombre'] if varias else ''
            proyecto.pastilla_orden = orden
            proyecto.metros_cuadrados = None if metros is None else metros.quantize(Decimal('0.01'))
            proyecto.save()

    from .project_media import collect_project_media, delete_project_media

    for proyecto in quitar:
        media = collect_project_media(proyecto)
        proyecto.delete()
        transaction.on_commit(lambda media=media: delete_project_media(media), robust=True)
    for proyecto in nuevos:
        # Como cualquier proyecto nuevo: su lista de control (api/office.py).
        sembrar_checklist(proyecto)
    for proyecto in fechas_cambiadas:
        recalcular_fechas_checklist(proyecto)


def _parcela(valor):
    if valor in (None, ''):
        return None
    return _entero(valor, 'La parcela', 0, 100000)


class EdificioSerializer(serializers.ModelSerializer):
    forjados = serializers.SerializerMethodField()

    class Meta:
        model = Edificio
        fields = ['id', 'nombre', 'usuario', 'parcela_bastidores', 'forjados', 'created_at']
        read_only_fields = ['created_at']

    def get_forjados(self, obj):
        request = self.context.get('request')
        if request is not None and not EdificioViewSet._es_oficina(request.user):
            # Los fantasmas no existen para la ferralla.
            return obj.forjados.filter(fantasma=False).count()
        return obj.forjados.count()

    def validate_nombre(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('Indica el nombre del edificio.')
        return value


class EdificioViewSet(viewsets.ModelViewSet):
    """Edificios. La oficina los crea y renombra; cada ferralla ve los suyos."""
    queryset = Edificio.objects.select_related('usuario').all()
    serializer_class = EdificioSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None
    http_method_names = ['get', 'post', 'put', 'patch', 'delete', 'head', 'options']

    @staticmethod
    def _es_oficina(user):
        return bool(user and (user.is_staff or user.is_superuser))

    def get_queryset(self):
        queryset = super().get_queryset()
        if not self._es_oficina(self.request.user):
            # Un edificio que solo tiene fantasmas tampoco existe para ella.
            queryset = queryset.filter(usuario=self.request.user).annotate(
                _reales=Count('forjados', filter=Q(forjados__fantasma=False)),
                _fantasmas=Count('forjados', filter=Q(forjados__fantasma=True)),
            ).exclude(_reales=0, _fantasmas__gt=0)
        usuario = self.request.query_params.get('usuario')
        if usuario and str(usuario).isdigit():
            queryset = queryset.filter(usuario_id=int(usuario))
        return queryset

    def _solo_oficina(self):
        if not self._es_oficina(self.request.user):
            raise PermissionDenied('Solo la oficina gestiona los edificios.')

    def perform_create(self, serializer):
        self._solo_oficina()
        serializer.save()

    def perform_update(self, serializer):
        self._solo_oficina()
        edificio = serializer.save()
        # Un edificio es de una sola ferralla: sus forjados de otra salen.
        edificio.forjados.exclude(usuario_id=edificio.usuario_id).update(edificio=None)

    def perform_destroy(self, instance):
        """Borra el edificio con todos sus forjados, solo si todos estan en
        estudio: lo que ya esta en la ferralla se borra proyecto a proyecto."""
        from .project_media import collect_project_media, delete_project_media

        self._solo_oficina()
        reales = sorted(instance.forjados.filter(fantasma=False).values_list('nombre', flat=True))
        if reales:
            raise serializers.ValidationError({
                'detail': f'Tiene forjados en la ferralla ({", ".join(reales[:5])}'
                          f'{"…" if len(reales) > 5 else ""}): solo se borra entero si todo está en estudio.',
            })
        with transaction.atomic():
            for proyecto in instance.forjados.all():
                media = collect_project_media(proyecto)
                proyecto.delete()
                transaction.on_commit(lambda media=media: delete_project_media(media), robust=True)
            instance.delete()

    @action(detail=True, methods=['get', 'put'], url_path='plantas')
    def plantas(self, request, pk=None):
        """El edificio en el editor (GET) y guardarlo (PUT {nombre,
        parcela_bastidores, fecha_inicio, en_estudio, plantas})."""
        self._solo_oficina()
        edificio = self.get_object()
        if request.method == 'GET':
            return Response(plantas_del_edificio(edificio))
        datos = request.data if isinstance(request.data, dict) else {}
        nombre = str(datos.get('nombre', edificio.nombre) or '').strip()
        en_estudio = bool(datos.get('en_estudio', not edificio.forjados.filter(fantasma=False).exists()))
        return self._guardar(edificio, datos, nombre, en_estudio, status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='planificacion')
    def planificacion(self, request, pk=None):
        """El ojo del edificio entero: aparta de la planificacion (o vuelve a
        poner) todo lo que tiene en estudio, sin borrarlo. {oculto: bool}."""
        self._solo_oficina()
        edificio = self.get_object()
        oculto = request.data.get('oculto') if isinstance(request.data, dict) else None
        if not isinstance(oculto, bool):
            return Response({'detail': 'Envía {oculto: true|false}.'}, status=400)
        forjados = edificio.forjados.filter(fantasma=True).update(oculto_planificacion=oculto)
        return Response({'oculto': oculto, 'forjados': forjados})

    @action(detail=False, methods=['get'], url_path='festivos')
    def festivos(self, request):
        """Los festivos de una ferralla (``?usuario=``): el editor cuenta los
        dias laborables como al guardar."""
        from .planning import festivos_de

        self._solo_oficina()
        usuario = request.query_params.get('usuario')
        usuario_id = int(usuario) if str(usuario or '').isdigit() else None
        return Response(sorted(dia.isoformat() for dia in festivos_de(usuario_id)))

    @action(detail=False, methods=['post'], url_path='con-plantas')
    def con_plantas(self, request):
        """Alta de un edificio con sus plantas: {nombre, usuario, en_estudio,
        parcela_bastidores, fecha_inicio, plantas}."""
        from django.contrib.auth.models import User

        self._solo_oficina()
        datos = request.data if isinstance(request.data, dict) else {}
        usuario = User.objects.filter(
            pk=datos.get('usuario') if str(datos.get('usuario') or '').isdigit() else None,
            is_staff=False, is_superuser=False,
        ).first()
        if usuario is None:
            return Response({'detail': 'Elige la ferralla del edificio.'}, status=400)
        edificio = Edificio(usuario=usuario)
        nombre = str(datos.get('nombre') or '').strip()
        return self._guardar(edificio, datos, nombre, bool(datos.get('en_estudio', True)), status.HTTP_201_CREATED)

    def _guardar(self, edificio, datos, nombre, en_estudio, codigo):
        if not nombre or len(nombre) > 200 or not NOMBRE_VALIDO.fullmatch(nombre):
            return Response({'detail': 'El nombre del edificio va sin espacios (letras, números, _, - o .).'}, status=400)
        try:
            with transaction.atomic():
                edificio.nombre = nombre
                if 'parcela_bastidores' in datos:
                    edificio.parcela_bastidores = _parcela(datos.get('parcela_bastidores'))
                edificio.save()
                guardar_plantas(edificio, datos, en_estudio)
        except PlanoEdificioError as error:
            return Response({'detail': str(error)}, status=400)
        except IntegrityError:
            return Response({'detail': f'Esa ferralla ya tiene un edificio {nombre}.'}, status=400)
        return Response(plantas_del_edificio(edificio), status=codigo)
