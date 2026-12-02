from decimal import Decimal, InvalidOperation
from datetime import time

from django.core.validators import MinValueValidator, RegexValidator
from datetime import timedelta

from django.db import models
from django.utils import timezone
from django.contrib.auth.models import User


def default_capture_active_days():
    return ['MON', 'TUE', 'WED', 'THU', 'FRI']


# =============================================================================
# FASE CHOICES
# =============================================================================
class Fase(models.TextChoices):
    INFERIOR = 'INFERIOR', 'Inferior'
    SUPERIOR = 'SUPERIOR', 'Superior'


class MesaQueueStatus(models.TextChoices):
    EN_COLA = 'EN_COLA', 'En Cola'
    MOSTRANDO = 'MOSTRANDO', 'Mostrando'
    HECHO = 'HECHO', 'Hecho'


class ModuloEstado(models.TextChoices):
    PENDIENTE = 'PENDIENTE', 'Pendiente'
    EN_PROGRESO = 'EN_PROGRESO', 'En Progreso'
    COMPLETADO = 'COMPLETADO', 'Completado'
    CERRADO = 'CERRADO', 'Cerrado'


class MesaTipo(models.TextChoices):
    INFERIOR = 'INFERIOR', 'Inferior'
    SUPERIOR = 'SUPERIOR', 'Superior'


class MaterialTipo(models.TextChoices):
    REFUERZO = 'REFUERZO', 'Refuerzo'
    BARRA_SOLAPE = 'BARRA_SOLAPE', 'Barra de solape de zuncho'
    ZUNCHO = 'ZUNCHO', 'Zuncho'
    SEPARADOR = 'SEPARADOR', 'Separador'
    PUNZO = 'PUNZO', 'Punzonamiento'


class MaterialOrigenCheck(models.TextChoices):
    PROYECTO = 'PROYECTO', 'Proyecto'
    GENERAL = 'GENERAL', 'General'


# =============================================================================
# CORE MODELS
# =============================================================================
class EstrategiaBastidor(models.TextChoices):
    SECUENCIAL = 'SECUENCIAL', 'Secuencial'
    AISLAR_CENTRAL_GIRADO = 'AISLAR_CENTRAL_GIRADO', 'Aislar central girado'


class EstrategiaColaSuperior(models.TextChoices):
    PLANIFICADA = 'PLANIFICADA', 'Alternancia planificada'
    ADAPTATIVA = 'ADAPTATIVA', 'Adaptar al avance real'
    # La ferralla ordena la cola superior a mano: se respeta tal cual y
    # solo se anaden al final los superiores que falten.
    MANUAL = 'MANUAL', 'Orden manual'


class PlantaTipo(models.TextChoices):
    """Donde va un forjado en su edificio, de abajo arriba."""
    SOTANO = 'SOTANO', 'Sótano'
    SEMISOTANO = 'SEMISOTANO', 'Semisótano'
    BAJA = 'BAJA', 'Planta baja'
    ENTREPLANTA = 'ENTREPLANTA', 'Entreplanta'
    PLANTA = 'PLANTA', 'Planta'
    CUBIERTA = 'CUBIERTA', 'Cubierta'
    CASETON = 'CASETON', 'Casetón'


_PLANTA_GRUPO = {
    PlantaTipo.SOTANO: 0, PlantaTipo.SEMISOTANO: 1, PlantaTipo.BAJA: 2,
    PlantaTipo.ENTREPLANTA: 3, PlantaTipo.PLANTA: 4, PlantaTipo.CUBIERTA: 5,
    PlantaTipo.CASETON: 6,
}


def orden_planta(tipo, numero):
    """Orden de abajo arriba: sotanos (el mas hondo primero), semisotano,
    baja, entreplanta, plantas, cubiertas y casetones. Sin planta, al final."""
    if not tipo or tipo not in _PLANTA_GRUPO:
        return 9999
    n = numero or 0
    return _PLANTA_GRUPO[tipo] * 1000 + (500 - n if tipo == PlantaTipo.SOTANO else n)


def etiqueta_planta(tipo, numero):
    """Como se escribe en los nombres: S2, SS, PB, M, P3, C, Casetón."""
    if not tipo:
        return None
    n = numero or ''
    return {
        PlantaTipo.SOTANO: f'S{n}',
        PlantaTipo.SEMISOTANO: 'SS',
        PlantaTipo.BAJA: 'PB',
        PlantaTipo.ENTREPLANTA: f'M{n}',
        PlantaTipo.PLANTA: f'P{n}',
        PlantaTipo.CUBIERTA: f'C{n}',
        PlantaTipo.CASETON: f'Casetón {n}'.strip(),
    }.get(tipo)


class Edificio(models.Model):
    """Un edificio (cada bloque de una obra es uno) agrupa sus forjados, que
    en la plataforma son proyectos. Todos sus forjados son de su ferralla."""
    nombre = models.CharField(max_length=200)
    usuario = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name='edificios',
    )
    # Bastidores que caben en la parcela de la obra, que comparten todas sus
    # plantas (Planificacion 2, api/acopio.py). Vacio: la obra no admite nada
    # antes del montaje y lo hecho espera en el patio de la ferralla.
    parcela_bastidores = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre', 'id']
        constraints = [
            models.UniqueConstraint(fields=['usuario', 'nombre'], name='unique_edificio_nombre_por_ferralla'),
        ]

    def __str__(self):
        return self.nombre


class Proyecto(models.Model):
    id = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    fecha_montaje = models.DateField(null=True, blank=True)
    usuario = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='proyectos')
    bastidor_longitud_cm = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=114,
        help_text='Longitud util del bastidor para calcular capacidad por espesor.'
    )
    peso_maximo_grua_kg = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Peso maximo que puede elevar la grua de la obra. Vacio significa sin limite configurado.',
    )
    modulos_previstos = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            'Total de modulos que tendra el proyecto aunque aun no esten todos '
            'subidos. Vacio => se usan los subidos. Sirve para el ritmo diario.'
        ),
    )
    # Dias laborables en que salen sus camiones, acabando el de antes del
    # montaje (lo elige Moden en Planificacion). Vacio: los justos con los
    # camiones al dia de la ferralla (api/acopio.py).
    dias_envio = models.PositiveSmallIntegerField(null=True, blank=True)
    datos_tecnicos_importados = models.BooleanField(
        default=False,
        help_text='Indica si ya se importo el fichero de datos tecnicos y se calcularon los grupos.'
    )
    fichero_datos_tecnicos = models.FileField(
        upload_to='datos_tecnicos/',
        blank=True,
        null=True,
        help_text='Ultima fuente tecnica valida importada para el proyecto.',
    )
    datos_tecnicos_actualizados_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    plano_archivo = models.FileField(
        upload_to='planos/',
        blank=True,
        null=True,
        help_text='Plano PDF del proyecto.',
    )
    # Antes era la documentacion en un ZIP (carpeta documentos/); los
    # proyectos de entonces pueden conservarlo aqui.
    despiece_archivo = models.FileField(
        upload_to='despieces/',
        blank=True,
        null=True,
        help_text=(
            'Excel de despiece del proyecto. Su pestaña ELEMENTOS SUELTOS es '
            'la que ve la ferralla en el dashboard.'
        ),
    )
    elementos_sueltos_archivo = models.FileField(
        upload_to='elementos_sueltos/',
        blank=True,
        null=True,
        help_text=(
            'Excel aparte de elementos sueltos, de antes del despiece. Ya no '
            'se sube; solo se lee si el proyecto no tiene despiece en Excel.'
        ),
    )
    # A prueba (solo se ven en staging): las etiquetas de los modulos que sube
    # Moden, que mandan sobre las que genera api/etiquetas.py, y el Excel del
    # resumen de kilos que la ferralla ve en la tarjeta del proyecto.
    etiquetas_archivo = models.FileField(
        upload_to='etiquetas/',
        blank=True,
        null=True,
        help_text='Etiquetas de los modulos subidas por Moden; sin ellas, las genera la aplicacion.',
    )
    resumen_kilos_archivo = models.FileField(
        upload_to='resumen_kilos/',
        blank=True,
        null=True,
        help_text='Excel con el resumen de kilos de los modulos, para revisarlos en obra.',
    )
    estrategia_bastidor = models.CharField(
        max_length=32,
        choices=EstrategiaBastidor.choices,
        default=EstrategiaBastidor.SECUENCIAL,
        help_text='Estrategia de agrupacion: SECUENCIAL = corte solo por longitud; '
                  'AISLAR_CENTRAL_GIRADO = separa modulos central_girado del resto.'
    )
    # Forjado de un edificio y su planta: agrupa y ordena de abajo arriba.
    edificio = models.ForeignKey(
        Edificio, null=True, blank=True, on_delete=models.SET_NULL, related_name='forjados',
    )
    planta_tipo = models.CharField(max_length=16, choices=PlantaTipo.choices, null=True, blank=True)
    planta_numero = models.SmallIntegerField(null=True, blank=True)
    # Pastilla (junta de dilatacion): una planta con varias se hormigona por
    # partes en dias distintos y cada parte es un forjado. El nombre viene de
    # la obra (1, 2, 3 por defecto) y el orden es el de montaje en la planta.
    pastilla = models.CharField(max_length=20, blank=True, default='')
    pastilla_orden = models.PositiveSmallIntegerField(default=0)
    # Superficie del forjado: con ella el editor de edificios estima los
    # modulos de lo que esta en estudio (api/edificios.py).
    metros_cuadrados = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    # Un proyecto en estudio que Moden aparta de la planificacion sin borrarlo.
    oculto_planificacion = models.BooleanField(default=False)
    # Archivado: sus ficheros se descargaron en un .zip y se borraron de la
    # plataforma; sus datos de fabricacion siguen en las estadisticas.
    archivado_at = models.DateTimeField(null=True, blank=True)
    archivado_por = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    # La oficina marca en el calendario que el montaje ya se hizo.
    montaje_realizado_at = models.DateTimeField(null=True, blank=True)
    # Fecha de montaje en obra que maneja la ferralla desde su dashboard.
    # Es suya, aparte de fecha_montaje (la de Moden, orientativa y para
    # ordenar ingenieria): ordena su cola y sin ella un proyecto no entra
    # en mesa. Si la ferralla la cambia, el admin ve una nota.
    fecha_montaje_obra = models.DateField(null=True, blank=True)
    fecha_montaje_obra_anterior = models.DateField(null=True, blank=True)
    fecha_montaje_obra_cambiada_at = models.DateTimeField(null=True, blank=True)
    # Un proyecto nuevo no sale en el dashboard de la ferralla ni se puede
    # poner en mesa hasta que ella lo acepta desde notificaciones. Lo que
    # crea la propia ferralla nace aceptado; si Moden lo pasa a otra
    # ferralla, vuelve a estar pendiente.
    aceptado_por_ferralla_at = models.DateTimeField(null=True, blank=True)
    # Fantasma: un proyecto que Moden simula para ver si su ferralla llegaria
    # (planificacion de Moden). Solo existe en el admin: la ferralla no lo ve
    # en ningun sitio ni entra en su plan. Al pasarlo a real le llega como
    # pendiente de aceptar, con lo que ya se haya preparado.
    fantasma = models.BooleanField(default=False)
    # Kilos de los elementos sueltos que van a obra fuera de los modulos: la
    # suma de la tabla elementos_sueltos de la base tecnica al importarla.
    # Vacio mientras la base tecnica no la trae.
    peso_elementos_sueltos_kg = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    def __str__(self):
        return self.nombre

    @property
    def orden_planta(self):
        return orden_planta(self.planta_tipo, self.planta_numero)

    @property
    def planta_etiqueta(self):
        return etiqueta_planta(self.planta_tipo, self.planta_numero)

    @property
    def bastidor_longitud_efectiva_cm(self):
        """Return the assigned ferralla's rack length, with a legacy fallback."""
        if self.usuario_id:
            try:
                value = self.usuario.profile.bastidor_longitud_cm
                value = Decimal(value)
                if value > 0:
                    return value
            except (UserProfile.DoesNotExist, TypeError, InvalidOperation):
                pass
        try:
            value = Decimal(self.bastidor_longitud_cm)
            return value if value > 0 else Decimal('114')
        except (TypeError, InvalidOperation):
            return Decimal('114')

    class Meta:
        db_table = 'api_proyecto'


class GrupoBastidor(models.Model):
    """
    Agrupacion fisica de modulos que comparten un bastidor de acopio.
    Una vez calculados son inmutables: un modulo reiniciado permanece en su grupo.

    Un bastidor puede dividirse temporalmente en varias partes de fabricacion
    (``dividido_de`` apunta a la raiz y ``sufijo`` las distingue: B, C...).
    Las partes solo existen para repartir el trabajo entre mesas; comparten
    el numero de bastidor real para almacenamiento y transporte.
    """
    id = models.AutoField(primary_key=True)
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='grupos_bastidor')
    indice = models.PositiveIntegerField(
        help_text='Numero de bastidor dentro del proyecto (1, 2, 3...). '
                  'Las divisiones comparten el indice de su raiz.'
    )
    dividido_de = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='divisiones',
        help_text='Bastidor raiz del que esta parte es una division de fabricacion.',
    )
    sufijo = models.CharField(
        max_length=2,
        blank=True,
        default='',
        help_text='Letra de la division (B, C...). Vacio en el bastidor raiz.',
    )
    mesa_preferida = models.ForeignKey(
        'Mesa',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='bastidores_fijados',
        help_text=(
            'Mesa inferior a la que la ferralla ha llevado este bastidor. '
            'Null => lo reparte el planificador por carga.'
        ),
    )
    en_espera = models.BooleanField(
        default=False,
        help_text=(
            'Apartado de las mesas (p.ej. sin acero cortado): ni el ni los '
            'modulos que le lleguen entran en cola hasta que se suelte.'
        ),
    )
    # Unido a mano: el planificador ya no lo divide solo para que las mesas
    # inferiores acaben el proyecto a la vez.
    sin_division_automatica = models.BooleanField(default=False)
    nombre = models.CharField(
        max_length=120,
        blank=True,
        default='',
        help_text='Alias opcional del grupo (p.ej. "Fachada norte"). Vacio => se usa el indice.'
    )
    asignado_a = models.ForeignKey(
        'GrupoMesas',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='grupos_bastidor_reservados',
        help_text='Grupo operativo al que se ha reservado este bastidor. Null => disponible.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.proyecto.nombre} - {self.etiqueta}"

    @property
    def es_division(self):
        return self.dividido_de_id is not None

    @property
    def raiz(self):
        """Bastidor real (el que se almacena y transporta)."""
        return self.dividido_de if self.dividido_de_id else self

    @property
    def etiqueta(self):
        """Nombre visible: 'Bastidor 2', 'Bastidor 2B' o el alias de la raiz con su letra."""
        raiz = self.raiz
        base = raiz.nombre or f'Bastidor {self.indice}'
        if not self.sufijo:
            return base
        return f'{base} {self.sufijo}' if raiz.nombre else f'{base}{self.sufijo}'

    class Meta:
        db_table = 'api_grupo_bastidor'
        ordering = ['proyecto', 'indice', 'sufijo']
        constraints = [
            models.UniqueConstraint(
                fields=['proyecto', 'indice', 'sufijo'],
                name='unique_grupo_indice_per_proyecto'
            ),
        ]



class TipoModulo(models.TextChoices):
    CENTRAL = 'CENTRAL', 'Central'
    CENTRAL_GIRADO = 'CENTRAL_GIRADO', 'Central girado'
    LADO_LARGO = 'LADO_LARGO', 'Lado largo'
    LADO_CORTO = 'LADO_CORTO', 'Lado corto'
    ESQUINA = 'ESQUINA', 'Esquina'


class Modulo(models.Model):
    id = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    tipo_modulo = models.CharField(
        max_length=32,
        choices=TipoModulo.choices,
        blank=True,
        default='',
        help_text='Tipologia del modulo para agrupacion: CENTRAL, CENTRAL_GIRADO, LADO_LARGO, LADO_CORTO, ESQUINA.'
    )
    num_bastidor = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Bastidor que le da Moden en la base tecnica (columna num_bastidor del resumen). '
                  'Si esta, los bastidores se hacen con el en vez de calcularlos.',
    )
    ancho_cm = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Ancho util del modulo para agrupacion en bastidor.'
    )
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='modulos')
    grupo_bastidor = models.ForeignKey(
        'GrupoBastidor',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='modulos',
        help_text='Grupo de bastidor al que pertenece el modulo. Se asigna al calcular los grupos.'
    )
    orden_intra = models.PositiveIntegerField(
        default=0,
        help_text=(
            'Posicion del modulo dentro de su GrupoBastidor (1..N). '
            'Se respeta tanto en la visualizacion del admin como en la cola '
            'operativa. Se reindexa al mover/reordenar via drag-drop.'
        ),
    )
    orden_intra_previo = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            'Posicion que tenia en el bastidor raiz antes de dividirlo; '
            'se usa para recomponer el orden al unir. Null si no esta dividido.'
        ),
    )
    
    # Estado por fase
    inferior_hecho = models.BooleanField(default=False)
    superior_hecho = models.BooleanField(default=False)
    estado = models.CharField(
        max_length=20,
        choices=ModuloEstado.choices,
        default=ModuloEstado.PENDIENTE
    )
    
    # Timestamp cuando ambas fases quedaron hechas
    completado_at = models.DateTimeField(null=True, blank=True)
    inferior_completado_at = models.DateTimeField(null=True, blank=True)
    superior_completado_at = models.DateTimeField(null=True, blank=True)
    superior_needed_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            'Momento desde el que produccion inferior necesita esta fase '
            'superior. Permite ordenar la mesa SUP por demanda real.'
        ),
    )

    # Cierre por supervisor
    cerrado = models.BooleanField(default=False)
    cerrado_at = models.DateTimeField(null=True, blank=True)
    cerrado_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='modulos_cerrados'
    )

    # Codigo de color de 4 posiciones para validacion de fotos
    codigos_color = models.CharField(
        max_length=8,
        default='xxxxxxxx',
        blank=True,
        help_text='Up to 8 chars: y=yellow, g=green, c=cyan, v=violet, m=magenta, o=orange, x=skip'
    )

    def __str__(self):
        return f"{self.nombre} ({self.proyecto.nombre})"

    @property
    def peso_total_kg(self):
        """Return a safe total only when both manufacturing phases are known."""
        detalles = getattr(self, '_prefetched_objects_cache', {}).get(
            'detalles_fase'
        )
        if detalles is None:
            detalles = self.detalles_fase.all()
        phase_weights = {}
        for detalle in detalles:
            if detalle.fase not in (Fase.INFERIOR, Fase.SUPERIOR):
                continue
            phase_weight = detalle.peso_total_kg
            if phase_weight is not None:
                phase_weights[detalle.fase] = Decimal(phase_weight)
        if set(phase_weights) != {Fase.INFERIOR, Fase.SUPERIOR}:
            return None
        return sum(phase_weights.values(), Decimal('0'))

    def actualizar_estado(self):
        """Update estado based on phase completion."""
        from django.utils import timezone
        if self.superior_hecho:
            self.superior_needed_at = None
        if self.cerrado:
            self.estado = ModuloEstado.CERRADO
        elif self.inferior_hecho and self.superior_hecho:
            self.estado = ModuloEstado.COMPLETADO
        elif self.inferior_hecho or self.superior_hecho:
            self.estado = ModuloEstado.EN_PROGRESO
        else:
            self.estado = ModuloEstado.PENDIENTE

        # Stamp / clear completado_at based on final estado
        if self.estado in (ModuloEstado.COMPLETADO, ModuloEstado.CERRADO):
            if self.completado_at is None:
                self.completado_at = timezone.now()
        else:
            self.completado_at = None

        self.save(update_fields=[
            'estado', 'inferior_hecho', 'superior_hecho', 'completado_at',
            'superior_needed_at',
        ])
        if self.estado in (ModuloEstado.COMPLETADO, ModuloEstado.CERRADO):
            # Ultimo modulo del proyecto: la cola de la linea pasa al siguiente.
            from api.queue_sync import retirar_proyecto_terminado
            retirar_proyecto_terminado(self.proyecto_id)

    def save(self, *args, **kwargs):
        from django.utils import timezone
        # Sync booleans if estado is changed manually (e.g. from Admin)
        if self.estado == ModuloEstado.COMPLETADO or self.estado == ModuloEstado.CERRADO:
            self.inferior_hecho = True
            self.superior_hecho = True
            if self.completado_at is None:
                self.completado_at = timezone.now()
        elif self.estado == ModuloEstado.PENDIENTE:
            self.inferior_hecho = False
            self.superior_hecho = False
            self.completado_at = None
        # EN_PROGRESO: clear completado_at if it was set
        elif self.estado == ModuloEstado.EN_PROGRESO and self.completado_at is not None:
            self.completado_at = None

        # Stamp phase transitions even when callers use update_fields. A reset
        # clears only its own timestamp; the other phase keeps its original date.
        changed_dates = []
        update_fields = kwargs.get('update_fields')
        previous_flags = None
        for phase in ('inferior', 'superior'):
            flag = f'{phase}_hecho'
            date_field = f'{phase}_completado_at'
            if update_fields is not None and flag not in update_fields and 'estado' not in update_fields:
                continue
            if getattr(self, flag):
                if getattr(self, date_field) is None:
                    if not self._state.adding:
                        if previous_flags is None:
                            previous_flags = type(self).objects.filter(pk=self.pk).values(
                                'inferior_hecho', 'superior_hecho',
                            ).first() or {}
                        if previous_flags.get(flag):
                            continue
                    setattr(self, date_field, timezone.now())
                    changed_dates.append(date_field)
            elif getattr(self, date_field) is not None:
                setattr(self, date_field, None)
                changed_dates.append(date_field)
        if update_fields is not None and changed_dates:
            kwargs['update_fields'] = set(update_fields) | set(changed_dates)
        super().save(*args, **kwargs)

    class Meta:
        db_table = 'api_modulo'


class ProyectoCheckDefinicion(models.Model):
    """Paso de la lista de control maestra (pantalla «Lista de control»).

    Todos los proyectos la siguen: crear, editar, reordenar o borrar un paso
    aqui se propaga a sus copias (ProyectoCheck.definicion) en cada proyecto.
    Al borrar, las copias completadas o con documentos se conservan como pasos
    propios del proyecto.
    """
    titulo = models.CharField(max_length=200)
    orden = models.PositiveIntegerField(default=0)
    # Que necesita el paso: una fecha limite (visible en el calendario) y/o un
    # documento de confirmacion (correo de aprobacion, PDF...). Se copian al
    # proyecto al sembrar; alli deciden que controles muestra cada fila.
    requiere_fecha = models.BooleanField(default=False)
    requiere_documento = models.BooleanField(default=False)
    # Plazo relativo al dia de montaje (D): la fecha limite del proyecto se
    # calcula como fecha_montaje - dias. Vacio = la fecha se pone a mano.
    dias_antes_montaje = models.PositiveIntegerField(null=True, blank=True)
    # Sin este paso completado el proyecto no se puede meter en produccion
    # (no se ofrece en «Gestionar» del dashboard del cliente).
    bloquea_produccion = models.BooleanField(default=False)
    # Pasos que deben estar completados antes de poder marcar este.
    requisitos = models.ManyToManyField(
        'self', symmetrical=False, blank=True, related_name='dependientes',
    )

    class Meta:
        ordering = ['orden', 'id']

    def __str__(self):
        return self.titulo


def _check_attachment_path(instance, filename):
    return f'controles/{instance.paso.proyecto_id}/{instance.paso_id}/{filename}'


class ProyectoCheck(models.Model):
    """Un paso de control de un proyecto concreto."""

    class Origen(models.TextChoices):
        PLANTILLA = 'PLANTILLA', 'Plantilla'
        MANUAL = 'MANUAL', 'Manual'

    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='checks')
    # Paso de la lista maestra del que es copia; vacio en los pasos propios del
    # proyecto y en los que quedaron sueltos al borrar su definicion.
    definicion = models.ForeignKey(
        ProyectoCheckDefinicion, null=True, blank=True, on_delete=models.SET_NULL, related_name='copias',
    )
    titulo = models.CharField(max_length=200)
    orden = models.PositiveIntegerField(default=0)
    origen = models.CharField(max_length=10, choices=Origen.choices, default=Origen.MANUAL)
    requiere_fecha = models.BooleanField(default=False)
    requiere_documento = models.BooleanField(default=False)
    fecha_limite = models.DateField(null=True, blank=True)
    # Copiados de la plantilla al sembrar. Con dias_antes_montaje la fecha
    # limite se recalcula al cambiar la fecha de montaje mientras el paso
    # siga pendiente.
    dias_antes_montaje = models.PositiveIntegerField(null=True, blank=True)
    bloquea_produccion = models.BooleanField(default=False)
    requisitos = models.ManyToManyField(
        'self', symmetrical=False, blank=True, related_name='dependientes',
    )
    completado = models.BooleanField(default=False)
    # Quien confirmo el paso y cuando. Se vacian al desmarcarlo.
    completado_at = models.DateTimeField(null=True, blank=True)
    completado_por = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    creado_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['orden', 'id']
        indexes = [
            models.Index(fields=['proyecto', 'completado']),
            models.Index(fields=['fecha_limite']),
        ]

    def __str__(self):
        return f'{self.proyecto_id}: {self.titulo}'

    @staticmethod
    def fecha_limite_para(fecha_montaje, dias_antes_montaje, festivos=None):
        """D - n; si cae en fin de semana o festivo, el dia laborable anterior de la oficina."""
        if fecha_montaje is None or dias_antes_montaje is None:
            return None
        from api.planning import laborable_oficina_anterior
        return laborable_oficina_anterior(fecha_montaje - timedelta(days=dias_antes_montaje), festivos)


class ProyectoCheckAdjunto(models.Model):
    """Documento de confirmacion de un paso (correo de aprobacion, PDF...).

    Vive en media/controles/<proyecto>/<check>/ y solo lo sirve /media/ a
    staff (api/media_access.py), igual que la lista de control.
    """
    paso = models.ForeignKey(ProyectoCheck, on_delete=models.CASCADE, related_name='adjuntos')
    archivo = models.FileField(upload_to=_check_attachment_path, max_length=500)
    nombre_original = models.CharField(max_length=255)
    tamano = models.PositiveIntegerField(default=0)
    subido_at = models.DateTimeField(auto_now_add=True)
    subido_por = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )

    class Meta:
        ordering = ['subido_at', 'id']

    def __str__(self):
        return self.nombre_original


class TrabajadorOficina(models.Model):
    nombre = models.CharField(max_length=150)
    activo = models.BooleanField(default=True)
    color = models.CharField(
        max_length=7, default='#2563eb',
        validators=[RegexValidator(r'^#[0-9a-fA-F]{6}$', 'Usa un color hexadecimal como #2563eb.')],
    )

    class Meta:
        ordering = ['nombre', 'id']


class EventoCalendario(models.Model):
    class Tipo(models.TextChoices):
        EVENTO = 'EVENTO', 'Evento'
        VACACIONES = 'VACACIONES', 'Vacaciones'
        # Dia sin fabricacion: no cuenta en el plan de las ferrallas.
        FESTIVO = 'FESTIVO', 'Festivo'

    titulo = models.CharField(max_length=200)
    tipo = models.CharField(max_length=16, choices=Tipo.choices, default=Tipo.EVENTO)
    inicio = models.DateField()
    fin = models.DateField()
    proyecto = models.ForeignKey(Proyecto, null=True, blank=True, on_delete=models.SET_NULL, related_name='eventos')
    trabajadores = models.ManyToManyField(TrabajadorOficina, blank=True, related_name='eventos')
    # Solo festivos: la ferralla a la que aplica; vacio, a todas (nacional).
    ferralla = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name='festivos',
    )
    notas = models.TextField(blank=True, max_length=4000)
    creado_por = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ['inicio', 'id']
        constraints = [models.CheckConstraint(condition=models.Q(fin__gte=models.F('inicio')), name='calendar_valid_dates')]


class DetalleModuloFase(models.Model):
    """
    Datos tecnicos y metricas importadas para cada modulo y fase.
    La fase INFERIOR representa la fabricacion inferior + montaje.
    """
    id = models.AutoField(primary_key=True)
    modulo = models.ForeignKey(
        Modulo,
        on_delete=models.CASCADE,
        related_name='detalles_fase'
    )
    fase = models.CharField(
        max_length=20,
        choices=Fase.choices
    )

    espesor_cm = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    peso_malla_inicial_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    peso_malla_final_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    # Malla hecha a mano, barra a barra cortada a medida (sin pedido ni
    # desperdicio). Su peso solo viene dentro del peso_total de la base tecnica.
    peso_malla_manual_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    desperdicio_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    cantidad_cortes = models.PositiveIntegerField(null=True, blank=True)
    cantidad_refuerzos = models.PositiveIntegerField(null=True, blank=True)
    peso_refuerzos_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)

    # Metricas especificas de la fase inferior + montaje.
    cantidad_zunchos = models.PositiveIntegerField(null=True, blank=True)
    peso_zunchos_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    cantidad_separadores = models.PositiveIntegerField(null=True, blank=True)
    peso_separadores_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    cantidad_punzos = models.PositiveIntegerField(null=True, blank=True)
    peso_punzos_kg = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)

    # Linear meters of each element kind (per phase totals).
    metros_refuerzos = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    metros_zunchos = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    metros_separadores = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    metros_punzos = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)

    dificultad_fabricacion = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    observaciones = models.TextField(blank=True, null=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.modulo.nombre} - {self.fase}"

    @property
    def capacidad_bastidor(self):
        try:
            longitud_bastidor = Decimal(
                self.modulo.proyecto.bastidor_longitud_efectiva_cm
            )
            ancho_modulo = Decimal(self.modulo.ancho_cm or self.espesor_cm)
        except (TypeError, InvalidOperation):
            return None
        if ancho_modulo <= 0:
            return None
        return max(int(longitud_bastidor / ancho_modulo), 0)

    @property
    def peso_total_kg(self):
        values = [
            self.peso_malla_final_kg,
            self.peso_malla_manual_kg,
            self.peso_refuerzos_kg,
            self.peso_zunchos_kg,
            self.peso_separadores_kg,
            self.peso_punzos_kg,
        ]
        if not any(value is not None for value in values):
            return None
        return sum(value for value in values if value is not None)

    @property
    def dificultad_calculada(self):
        """
        Heuristic difficulty score per phase.

        Time units: cut=1, weld=2, color ribbon=1.5.

        Each element contributes (cantidad*2 + metros_lineales) welds at
        its extremes plus one weld every linear meter. Separators count
        x3 (2 bottom bars + 1 top), zunchos and punzos x4. Color ribbons
        only apply on SUPERIOR phase and come from modulo.codigos_color
        (any char != 'x' counts as one ribbon). Weight is normalized /100.
        """
        def _num(value):
            if value is None or value == '':
                return Decimal('0')
            try:
                return Decimal(value)
            except (TypeError, InvalidOperation):
                return Decimal('0')

        cortes = _num(self.cantidad_cortes)
        is_sup = self.fase == Fase.SUPERIOR

        # Soldaduras por elemento
        def _welds(count, meters, multiplier):
            return (count * Decimal('2') + meters) * multiplier

        welds = Decimal('0')
        welds += _welds(_num(self.cantidad_refuerzos), _num(self.metros_refuerzos), Decimal('1'))
        if not is_sup:
            # Separadores: la DB actual aún no trae longitud; asumir 2m por unidad
            sep_count = _num(self.cantidad_separadores)
            sep_meters = _num(self.metros_separadores)
            if sep_meters <= 0 and sep_count > 0:
                sep_meters = sep_count * Decimal('2')
            welds += _welds(sep_count, sep_meters, Decimal('3'))
            welds += _welds(_num(self.cantidad_zunchos), _num(self.metros_zunchos), Decimal('4'))
            welds += _welds(_num(self.cantidad_punzos), _num(self.metros_punzos), Decimal('4'))

        time_units = cortes * Decimal('1') + welds * Decimal('2')

        # Color ribbons: only SUPERIOR, count non-'x' chars in modulo code.
        if is_sup and self.modulo and self.modulo.codigos_color:
            ribbons = sum(1 for c in self.modulo.codigos_color if c and c.lower() != 'x')
            time_units += Decimal(ribbons) * Decimal('1.5')

        # Weight component (normalized /100 as modules are heavy).
        weight_component = Decimal('0')
        total_weight = self.peso_total_kg
        if total_weight is not None:
            try:
                weight_component = Decimal(total_weight) / Decimal('100')
            except (TypeError, InvalidOperation):
                weight_component = Decimal('0')

        return float(time_units + weight_component)

    class Meta:
        db_table = 'api_detalle_modulo_fase'
        ordering = ['modulo', 'fase']
        constraints = [
            models.UniqueConstraint(
                fields=['modulo', 'fase'],
                name='unique_detalle_modulo_por_fase'
            ),
            models.CheckConstraint(
                check=models.Q(fase__in=[Fase.INFERIOR, Fase.SUPERIOR]),
                name='check_detalle_modulo_fase_valid'
            ),
        ]
        indexes = [
            models.Index(fields=['modulo', 'fase']),
            models.Index(fields=['fase']),
        ]


class ImagenStatus(models.TextChoices):
    DRAFT = 'DRAFT', 'Borrador'
    PUBLISHED = 'PUBLISHED', 'Publicado'
    ARCHIVED = 'ARCHIVED', 'Archivado'


class Imagen(models.Model):
    id = models.AutoField(primary_key=True)
    url = models.CharField(max_length=500, blank=True, null=True)
    # Imagen del mismo paso para el monitor (pantalla principal del mini-PC).
    # El player y el supervisor usan siempre ``url``; sin esta, el monitor
    # tambien. Mismo indice: un paso, una fila, dos archivos.
    url_monitor = models.CharField(max_length=500, blank=True, null=True)
    archivo = models.FileField(upload_to='imagenes/', blank=True, null=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    tipo = models.CharField(max_length=200, blank=True, null=True)  # Legacy field
    modulo = models.ForeignKey(Modulo, on_delete=models.CASCADE, related_name='imagenes')
    
    # New fields for phase/sequence management
    fase = models.CharField(
        max_length=20,
        choices=Fase.choices,
        default=Fase.INFERIOR
    )
    orden = models.PositiveIntegerField(default=1)
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(
        max_length=20,
        choices=ImagenStatus.choices,
        default=ImagenStatus.DRAFT
    )
    activo = models.BooleanField(default=True)
    checksum = models.CharField(max_length=64, blank=True, null=True)

    def __str__(self):
        return f"{self.fase} - {self.orden} - {self.url}"

    class Meta:
        db_table = 'api_imagen'
        constraints = [
            models.UniqueConstraint(
                fields=['modulo', 'fase', 'orden', 'version'],
                name='unique_imagen_modulo_fase_orden_version'
            ),
            models.CheckConstraint(
                check=models.Q(fase__in=[Fase.INFERIOR, Fase.SUPERIOR]),
                name='check_imagen_fase_valid'
            ),
        ]
        indexes = [
            models.Index(fields=['modulo']),
            models.Index(fields=['modulo', 'fase']),
            models.Index(fields=['modulo', 'fase', 'orden']),
        ]


class FotoFabricacion(models.Model):
    """
    Foto de evidencia capturada durante la fabricacion.
    Separada de Imagen (planos) -- estas son capturas de camara
    tomadas en cada paso de proyeccion como evidencia de calidad.
    """
    id = models.AutoField(primary_key=True)
    modulo = models.ForeignKey(
        Modulo,
        on_delete=models.CASCADE,
        related_name='fotos_fabricacion'
    )
    mesa = models.ForeignKey(
        'Mesa',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='fotos_capturadas'
    )
    fase = models.CharField(
        max_length=20,
        choices=Fase.choices
    )
    paso = models.PositiveIntegerField(
        help_text="Indice de imagen (0-based) en el que se capturo la foto"
    )
    imagen_referencia = models.ForeignKey(
        Imagen,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='fotos_evidencia',
        help_text="Imagen de plano que se estaba proyectando al capturar esta foto"
    )
    url = models.CharField(
        max_length=500,
        help_text="Ruta URL relativa al archivo de foto almacenado"
    )
    capturada_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    filename_original = models.CharField(max_length=255, blank=True, null=True)
    file_size = models.PositiveIntegerField(null=True, blank=True, help_text="Tamano del archivo en bytes")
    check_result = models.BooleanField(
        null=True,
        blank=True,
        help_text="Resultado de la validacion de colores. null = foto no pasada por check."
    )
    check_detail = models.JSONField(
        null=True,
        blank=True,
        help_text="Detalle del algoritmo: expected, detected, pixel_ratios, min_ratio."
    )

    def __str__(self):
        fase_pref = "INF" if self.fase == "INFERIOR" else "SUP"
        return f"Foto {self.modulo.nombre} {fase_pref}-paso{self.paso} ({self.capturada_at})"

    class Meta:
        db_table = 'api_foto_fabricacion'
        ordering = ['-capturada_at']
        indexes = [
            models.Index(fields=['modulo', 'fase']),
            models.Index(fields=['modulo', 'fase', 'paso']),
            models.Index(fields=['mesa']),
        ]


class GrupoMesas(models.Model):
    """
    Grupo operativo de 3 mesas para una ferralla:
    INFERIOR_1, INFERIOR_2 y SUPERIORES.
    """
    id = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    usuario = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='grupos_mesas'
    )
    proyecto_actual = models.ForeignKey(
        Proyecto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='grupos_mesas_activos',
    )
    estrategia_cola_superior = models.CharField(
        max_length=20,
        choices=EstrategiaColaSuperior.choices,
        default=EstrategiaColaSuperior.PLANIFICADA,
        help_text=(
            'PLANIFICADA mantiene la alternancia teorica. ADAPTATIVA '
            'prioriza los superiores ya requeridos por las mesas inferiores. '
            'MANUAL respeta el orden que ponga la ferralla.'
        ),
    )
    estrategia_cola_superior_previa = models.CharField(
        max_length=20,
        blank=True,
        default='',
        help_text='Estrategia automatica a la que volver al salir del orden manual.',
    )
    activa = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.usuario.username} - {self.nombre}"

    def ensure_default_mesas(self):
        """Crea las mesas por defecto del grupo solo si nace vacio.

        Default: tres mesas con indice global 1..3 nombradas 'Mesa N',
        con tipos (INF, INF, SUP). Despues del primer alta no recrea
        nada para no revertir modificaciones del cliente.
        """
        if self.mesas.exists():
            return
        defaults = [
            (1, MesaTipo.INFERIOR),
            (2, MesaTipo.INFERIOR),
            (3, MesaTipo.SUPERIOR),
        ]
        for indice, tipo in defaults:
            Mesa.objects.create(
                nombre=f"Mesa {indice}",
                usuario=self.usuario,
                grupo=self,
                tipo=tipo,
                indice=indice,
            )

    class Meta:
        db_table = 'api_grupo_mesas'
        ordering = ['usuario__username', 'nombre']
        constraints = [
            models.UniqueConstraint(
                fields=['usuario', 'nombre'],
                name='unique_grupo_mesas_nombre_por_usuario'
            ),
        ]


class GrupoMesasProyecto(models.Model):
    """
    Cola ordenada de proyectos asignados a un grupo operativo de mesas.
    El primero (orden mas bajo) es el que se esta fabricando ahora mismo;
    los siguientes entraran cuando el actual se agote. Un mismo proyecto
    puede estar en la cola de varios grupos operativos a la vez (fabricacion
    en paralelo).
    """
    id = models.AutoField(primary_key=True)
    grupo_mesas = models.ForeignKey(
        'GrupoMesas',
        on_delete=models.CASCADE,
        related_name='proyectos_cola',
    )
    proyecto = models.ForeignKey(
        Proyecto,
        on_delete=models.CASCADE,
        related_name='colas_grupos_mesas',
    )
    orden = models.PositiveIntegerField(
        default=0,
        help_text='Posicion en la cola. Menor => antes se fabrica.'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.grupo_mesas.nombre} #{self.orden}: {self.proyecto.nombre}"

    class Meta:
        db_table = 'api_grupo_mesas_proyecto'
        ordering = ['grupo_mesas', 'orden']
        constraints = [
            models.UniqueConstraint(
                fields=['grupo_mesas', 'proyecto'],
                name='unique_proyecto_por_grupo_mesas'
            ),
        ]


class Mesa(models.Model):
    id = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='mesas')
    grupo = models.ForeignKey(
        'GrupoMesas',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mesas'
    )
    tipo = models.CharField(
        max_length=20,
        choices=MesaTipo.choices,
        default=MesaTipo.INFERIOR,
    )
    indice = models.PositiveIntegerField(default=1)
    activa = models.BooleanField(
        default=True,
        help_text='Si False, el planificador la ignora pero se conserva (mesa en mantenimiento o proyector roto).',
    )

    # Cache visual (source of truth is MesaQueueItem with status MOSTRANDO)
    imagen_actual = models.ForeignKey(
        Imagen,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mesas_asignadas'
    )
    ultima_actualizacion = models.DateTimeField(auto_now=True)
    
    # Operational state
    # Operational state
    locked = models.BooleanField(default=False)
    blackout = models.BooleanField(default=False)
    last_seen = models.DateTimeField(null=True, blank=True)

    # Reported by the visor's heartbeat so the dashboard can flag a
    # mini-PC whose local capture service is down or whose lens looks
    # dirty. null => nothing reported yet.
    capture_service_online = models.BooleanField(null=True, blank=True)
    camera_sharpness = models.CharField(
        max_length=16,
        null=True,
        blank=True,
        help_text="Reported by the mini-PC: 'ok' | 'warning' | 'blurry' | 'unknown'.",
    )
    image_rotation = models.PositiveSmallIntegerField(
        default=180,
        help_text='Rotacion de las capturas de esta mesa: 0, 90, 180 o 270 grados.',
    )
    capture_config_revision = models.PositiveBigIntegerField(default=1)
    capture_config_applied_revision = models.PositiveBigIntegerField(default=0)
    capture_config_requested_at = models.DateTimeField(null=True, blank=True)
    capture_config_applied_at = models.DateTimeField(null=True, blank=True)
    capture_config_error = models.TextField(blank=True, default='')
    # Latest result of a _check slide. Source of truth for both the
    # player (mini-PC) and the visor (dashboard) so they show the same
    # success/error/no_camera overlay and apply the same SPACE-to-clear
    # block. Cleared by an explicit POST to clear_check_overlay/.
    check_overlay = models.CharField(
        max_length=16,
        null=True,
        blank=True,
        help_text="Latest _check result for this mesa: 'success' | 'error' | 'no_camera' | null.",
    )

    # Device Pairing (PoC)
    device_token_hash = models.CharField(max_length=128, null=True, blank=True, unique=True)
    # Raw token handed to the mini-PC right after pairing. It lives here only
    # until the device authenticates once with it (see
    # DeviceViewSet._authenticate_device), so a lost /device/status response
    # over bad Wi-Fi can be retried without re-pairing.
    pending_device_token = models.CharField(max_length=128, null=True, blank=True)
    pairing_code = models.CharField(max_length=10, null=True, blank=True)
    pairing_code_expires_at = models.DateTimeField(null=True, blank=True)
    mapper_enabled = models.BooleanField(default=False)
    current_image_index = models.IntegerField(default=0)
    calibration_json = models.JSONField(null=True, blank=True)
    last_error = models.TextField(null=True, blank=True)

    def __str__(self):
        return self.nombre

    class Meta:
        db_table = 'api_mesa'
        constraints = [
            models.UniqueConstraint(
                fields=['grupo', 'indice'],
                condition=models.Q(grupo__isnull=False),
                name='unique_indice_por_grupo_mesas'
            ),
        ]


# =============================================================================
# DEVICE PAIRING SESSION (Option B - Generic Pairing)
# =============================================================================
class PairingSession(models.Model):
    """
    Temporary session for device pairing when mesa is not yet known.
    Allows device to show code, then admin chooses which mesa to link.
    """
    id = models.AutoField(primary_key=True)
    pairing_code = models.CharField(max_length=10, unique=True)
    expires_at = models.DateTimeField()
    
    # Once paired, store the token hash and linked mesa
    device_token_hash = models.CharField(max_length=128, null=True, blank=True)
    mesa = models.ForeignKey(Mesa, on_delete=models.CASCADE, null=True, blank=True)
    
    # Session metadata
    created_at = models.DateTimeField(auto_now_add=True)
    device_info = models.JSONField(null=True, blank=True)  # User-agent, IP, etc.
    
    class Meta:
        db_table = 'api_pairing_session'
    
    def __str__(self):
        return f"Pairing {self.pairing_code} -> {self.mesa.nombre if self.mesa else 'unlinked'}"




class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    telefono = models.CharField(max_length=20, blank=True, null=True)
    direccion = models.CharField(max_length=300, blank=True, null=True)
    coordinador = models.CharField(max_length=100, blank=True, null=True)
    password_texto_plano = models.CharField(max_length=128, blank=True, null=True)
    bastidor_longitud_cm = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=114,
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Longitud util de los bastidores de esta ferralla.',
    )
    capture_active_days = models.JSONField(default=default_capture_active_days)
    capture_start_time = models.TimeField(default=time(6, 50))
    capture_end_time = models.TimeField(default=time(15, 0))
    # Jornada por dia: {"MON": ["06:50", "15:00"], "FRI": ["06:50", "13:00"]}.
    # Vacio => todos los dias activos con capture_start_time/capture_end_time.
    # Los tres campos anteriores se mantienen sincronizados (dias activos,
    # inicio mas temprano y fin mas tardio) para lo que aun los lee.
    capture_horario = models.JSONField(default=dict, blank=True)
    # Turnos (api/turnos.py): [{"nombre": "Noche", "activo": true,
    # "horario": {"MON": ["19:00", "05:00"], ...}}]. Vacio => el horario de
    # arriba como un unico turno. capture_horario y los demas se mantienen
    # sincronizados (todos los turnos juntos) para lo que aun los lee.
    turnos = models.JSONField(default=list, blank=True)
    capture_interval_seconds = models.PositiveIntegerField(default=20)
    # Camiones que puede sacar al dia hacia las obras (api/acopio.py).
    camiones_por_dia = models.PositiveSmallIntegerField(default=4)
    # Modulos que puede fabricar al dia como mucho, segun Moden: con el patio
    # lleno, dice que obras no llegan a su montaje (api/acopio.py). Vacio: no se mira.
    modulos_dia_max = models.PositiveSmallIntegerField(null=True, blank=True)

    def horario_por_dia(self):
        """{'MON': (time, time), ...} solo con los dias de trabajo."""
        from datetime import datetime
        horario = self.capture_horario or {}
        resultado = {}
        if horario:
            for dia in ('MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'):
                tramo = horario.get(dia)
                if not tramo or len(tramo) != 2:
                    continue
                try:
                    inicio = datetime.strptime(tramo[0], '%H:%M').time()
                    fin = datetime.strptime(tramo[1], '%H:%M').time()
                except (TypeError, ValueError):
                    continue
                resultado[dia] = (inicio, fin)
            return resultado
        for dia in self.capture_active_days or []:
            resultado[dia] = (self.capture_start_time, self.capture_end_time)
        return resultado

    def __str__(self):
        return f"Perfil de {self.user.username}"

    class Meta:
        db_table = 'api_userprofile'


class HistorialTurnos(models.Model):
    """Los turnos de una ferralla (horario y personas) desde una fecha.

    Las estadisticas de cada dia usan los vigentes ese dia, asi que cambiar
    los turnos no reescribe el pasado. Antes de la primera version vale la
    primera; sin ninguna, los de UserProfile.turnos.
    """
    ferralla = models.ForeignKey(User, on_delete=models.CASCADE, related_name='historial_turnos')
    desde = models.DateField()
    # Mismo formato que UserProfile.turnos (los apagados incluidos).
    turnos = models.JSONField(default=list)
    creado_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['ferralla', 'desde']
        constraints = [
            models.UniqueConstraint(fields=['ferralla', 'desde'], name='historial_turnos_una_version_por_dia'),
        ]

    def __str__(self):
        return f'{self.ferralla_id} desde {self.desde}'


class FerrallaContacto(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='contactos')
    nombre = models.CharField(max_length=120, blank=True)
    cargo = models.CharField(max_length=120, blank=True)
    telefono = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    orden = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.nombre or 'Contacto'} - {self.user.username}"

    class Meta:
        db_table = 'api_ferralla_contacto'
        ordering = ['orden', 'id']


class FerrallaDireccion(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='direcciones')
    nombre = models.CharField(max_length=120, blank=True)
    direccion = models.TextField(blank=True)
    orden = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.nombre or 'Direccion'} - {self.user.username}"

    class Meta:
        db_table = 'api_ferralla_direccion'
        ordering = ['orden', 'id']


# =============================================================================
# QUEUE MODELS
# =============================================================================
class ModuloQueue(models.Model):
    """
    Cola de planificación de módulos por proyecto.
    Una cola por proyecto.
    """
    id = models.AutoField(primary_key=True)
    proyecto = models.OneToOneField(
        Proyecto,
        on_delete=models.CASCADE,
        related_name='modulo_queue'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='modulo_queues_creadas'
    )
    activa = models.BooleanField(default=True)

    def __str__(self):
        return f"Cola: {self.proyecto.nombre}"

    class Meta:
        db_table = 'api_modulo_queue'


class ModuloQueueItem(models.Model):
    """
    Item en la cola de módulos (ordenable).
    """
    id = models.AutoField(primary_key=True)
    queue = models.ForeignKey(
        ModuloQueue,
        on_delete=models.CASCADE,
        related_name='items'
    )
    modulo = models.ForeignKey(
        Modulo,
        on_delete=models.CASCADE,
        related_name='queue_items'
    )
    position = models.PositiveIntegerField(default=0)
    added_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='modulo_queue_items_added'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.queue.proyecto.nombre} - {self.modulo.nombre} (pos: {self.position})"

    class Meta:
        db_table = 'api_modulo_queue_item'
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(
                fields=['queue', 'modulo'],
                name='unique_modulo_in_queue'
            ),
        ]
        indexes = [
            models.Index(fields=['queue', 'position']),
            models.Index(fields=['modulo']),
        ]


class MesaQueueItem(models.Model):
    """
    WorkItem: trabajo asignado a una mesa (cola ejecutable).
    Cada item es una fase de un módulo con su imagen concreta.
    """
    id = models.AutoField(primary_key=True)
    mesa = models.ForeignKey(
        Mesa,
        on_delete=models.CASCADE,
        related_name='queue_items'
    )
    modulo = models.ForeignKey(
        Modulo,
        on_delete=models.CASCADE,
        related_name='mesa_queue_items'
    )
    fase = models.CharField(
        max_length=20,
        choices=Fase.choices
    )
    imagen = models.ForeignKey(
        Imagen,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mesa_queue_items'
    )
    position = models.PositiveIntegerField(default=0)
    plan_group_index = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Indice de grupo de bastidor dentro de la planificacion automatica.'
    )
    resume_image_index = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            'Imagen por la que iba esta fase cuando se aparto de la mesa; '
            'al volver a mostrarse continua desde ahi.'
        ),
    )
    status = models.CharField(
        max_length=20,
        choices=MesaQueueStatus.choices,
        default=MesaQueueStatus.EN_COLA
    )
    
    # Assignment tracking
    assigned_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mesa_queue_items_assigned'
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    
    # Completion tracking
    done_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='mesa_queue_items_done'
    )
    done_at = models.DateTimeField(null=True, blank=True)
    # Paso de revision del supervisor (imagen con 'supervisor' en el nombre):
    # cuando se paso con espacio y siguiente a la vez. La llegada a ese paso
    # es su PASO en EventoFabricacion: la diferencia es la espera.
    revisado_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Mesa {self.mesa.nombre} - {self.modulo.nombre} ({self.fase}) - {self.status}"

    def save(self, *args, **kwargs):
        # When only moving/reordering (mesa/position), skip image-module consistency checks.
        update_fields = kwargs.get('update_fields')
        should_validate_image_link = (
            update_fields is None
            or any(field in update_fields for field in ['imagen', 'imagen_id', 'modulo', 'modulo_id', 'fase'])
        )

        # Validate that imagen belongs to the same modulo and fase if imagen is present.
        if should_validate_image_link and self.imagen:
            if self.imagen.modulo_id != self.modulo_id:
                raise ValueError(
                    f"Imagen {self.imagen_id} no pertenece al módulo {self.modulo_id}"
                )
            if self.imagen.fase != self.fase:
                raise ValueError(
                    f"Imagen {self.imagen_id} es fase {self.imagen.fase}, no {self.fase}"
                )
        super().save(*args, **kwargs)

    def marcar_hecho(self, user=None):
        """Mark this item as done and update module phase status."""
        from django.utils import timezone
        
        self.status = MesaQueueStatus.HECHO
        # Handle AnonymousUser (if coming from unrestrained API)
        if user and not user.is_authenticated:
            user = None
        self.done_by = user
        self.done_at = timezone.now()
        self.save()  # Ensure HECHO status is persisted
        from api.queue_sync import close_showing_interval
        close_showing_interval(self, 'FIN')
        
        # Also update the module phase status
        if self.fase == Fase.INFERIOR:
            self.modulo.inferior_hecho = True
            if (
                not self.modulo.superior_hecho
                and self.modulo.superior_needed_at is None
            ):
                self.modulo.superior_needed_at = self.done_at
        else:
            self.modulo.superior_hecho = True
            self.modulo.superior_needed_at = None
        self.modulo.actualizar_estado()

    class Meta:
        db_table = 'api_mesa_queue_item'
        ordering = ['position']
        constraints = [
            # Allow historical HECHO rows, but keep at most one active assignment.
            models.UniqueConstraint(
                fields=['modulo', 'fase'],
                condition=models.Q(
                    status__in=[MesaQueueStatus.EN_COLA, MesaQueueStatus.MOSTRANDO]
                ),
                name='unique_active_modulo_fase_assignment'
            ),
            models.CheckConstraint(
                check=models.Q(fase__in=[Fase.INFERIOR, Fase.SUPERIOR]),
                name='check_mesa_queue_item_fase_valid'
            ),
            models.CheckConstraint(
                check=models.Q(status__in=[
                    MesaQueueStatus.EN_COLA,
                    MesaQueueStatus.MOSTRANDO,
                    MesaQueueStatus.HECHO
                ]),
                name='check_mesa_queue_item_status_valid'
            ),
        ]
        indexes = [
            models.Index(fields=['mesa', 'position']),
            models.Index(fields=['mesa', 'status']),
            models.Index(fields=['modulo', 'fase']),
            models.Index(fields=['mesa', 'plan_group_index']),
        ]


# =============================================================================
# SHOPPING LIST (lista de compra de materiales)
# =============================================================================
class MaterialPieza(models.Model):
    """One row per individual piece imported from the per-project materials .db.

    Refuerzos and barras_solape carry an explicit `capa` column in the source
    .db. Zunchos, separadores and punzos do not — by domain rule they always
    belong to the inferior phase, so the importer stores them as INFERIOR.
    `subtipo` is the canonical identifier within a tipo: '10' for Ø10,
    'Z1' for zuncho Z1, '20' for separador altura 20cm, etc.
    """
    proyecto = models.ForeignKey(
        Proyecto,
        on_delete=models.CASCADE,
        related_name='materiales',
    )
    modulo = models.ForeignKey(
        Modulo,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='materiales',
    )
    tipo = models.CharField(max_length=20, choices=MaterialTipo.choices)
    capa = models.CharField(max_length=20, choices=Fase.choices)
    subtipo = models.CharField(max_length=40)
    longitud = models.DecimalField(max_digits=10, decimal_places=4)

    class Meta:
        db_table = 'api_material_pieza'
        indexes = [
            models.Index(fields=['proyecto', 'tipo', 'subtipo']),
            models.Index(fields=['modulo', 'capa']),
        ]

    def __str__(self):
        return f"{self.tipo} {self.subtipo} · {self.longitud}m"


class MaterialInformado(models.Model):
    """Per-project, per-material-key state of the shopping-list checkbox.

    `origen` differentiates whether a row was marked from the per-project
    modal ('PROYECTO') or propagated from the general aggregated view
    ('GENERAL'), so unchecking from the general view only affects rows
    it itself marked, leaving manual per-project marks alone.
    """
    proyecto = models.ForeignKey(
        Proyecto,
        on_delete=models.CASCADE,
        related_name='materiales_informados',
    )
    clave_material = models.CharField(max_length=80)
    informado = models.BooleanField(default=False)
    origen = models.CharField(
        max_length=20,
        choices=MaterialOrigenCheck.choices,
        null=True,
        blank=True,
    )
    fecha_marcado = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'api_material_informado'
        constraints = [
            models.UniqueConstraint(
                fields=['proyecto', 'clave_material'],
                name='unique_material_informado_proyecto_clave',
            ),
        ]
        indexes = [
            models.Index(fields=['proyecto', 'informado']),
            models.Index(fields=['clave_material']),
        ]

    def __str__(self):
        return f"{self.proyecto_id} · {self.clave_material} = {self.informado}"


class EventoFabricacionTipo(models.TextChoices):
    INICIO = 'INICIO', 'Empieza a mostrarse'
    PASO = 'PASO', 'Cambio de imagen'
    PAUSA = 'PAUSA', 'Se aparta de la mesa'
    FIN = 'FIN', 'Marcado hecho'


class EventoFabricacion(models.Model):
    """Registro de lo que pasa con una fase mientras esta en una mesa.

    Con estos eventos se mide el tiempo real de fabricacion: cada tramo
    entre INICIO/PASO y PAUSA/FIN es tiempo con la fase en pantalla, y los
    PASO dicen cuanto cuesta cada imagen. Se borra con su item.
    """
    id = models.AutoField(primary_key=True)
    item = models.ForeignKey(
        MesaQueueItem,
        on_delete=models.CASCADE,
        related_name='eventos',
    )
    mesa = models.ForeignKey(
        Mesa,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='eventos_fabricacion',
    )
    modulo = models.ForeignKey(
        Modulo,
        on_delete=models.CASCADE,
        related_name='eventos_fabricacion',
    )
    fase = models.CharField(max_length=20, choices=Fase.choices)
    tipo = models.CharField(max_length=10, choices=EventoFabricacionTipo.choices)
    paso = models.PositiveIntegerField(null=True, blank=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = 'api_evento_fabricacion'
        ordering = ['at', 'id']
        indexes = [
            models.Index(fields=['item', 'at'], name='evento_fab_item_at_idx'),
        ]

    def __str__(self):
        return f'{self.tipo} {self.fase} {self.modulo_id} @ {self.at:%d/%m %H:%M}'


class LogMiniPC(models.Model):
    """Lineas de un log del mini-PC de una mesa, subidas por su servicio de
    captura para poder leerlas sin nadie en la fabrica."""
    FICHEROS = ('player-watchdog.log', 'auto-update.log', 'capture-service-error.log')

    id = models.AutoField(primary_key=True)
    mesa = models.ForeignKey(Mesa, on_delete=models.CASCADE, related_name='logs_minipc')
    fichero = models.CharField(max_length=64)
    contenido = models.TextField()
    recibido_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = 'api_log_minipc'
        ordering = ['-recibido_at', '-id']
        verbose_name = 'log de mini-PC'
        verbose_name_plural = 'logs de mini-PC'

    def __str__(self):
        return f'{self.mesa} {self.fichero} @ {self.recibido_at:%d/%m %H:%M}'


class PausaMesaTipo(models.TextChoices):
    PUNTUAL = 'PUNTUAL', 'Una vez'
    DIARIA = 'DIARIA', 'Cada día'


class PausaMesa(models.Model):
    """Moden para una mesa desde el admin (formacion, luz que no deja ver la
    proyeccion...). La mesa conserva su cola y sus bastidores pero muestra
    "Mesa en pausa" y no avanza; la ferralla no la puede quitar.

    PUNTUAL: de ``inicio`` a ``fin`` (sin fin, hasta que se reanude).
    DIARIA: cada dia de ``hora_desde`` a ``hora_hasta`` desde ``inicio``
    hasta que se quite, que le pone ``fin``.
    """
    id = models.AutoField(primary_key=True)
    mesa = models.ForeignKey(Mesa, on_delete=models.CASCADE, related_name='pausas')
    tipo = models.CharField(max_length=16, choices=PausaMesaTipo.choices, default=PausaMesaTipo.PUNTUAL)
    motivo = models.CharField(max_length=200, blank=True, default='')
    inicio = models.DateTimeField(default=timezone.now)
    fin = models.DateTimeField(null=True, blank=True)
    hora_desde = models.TimeField(null=True, blank=True)
    hora_hasta = models.TimeField(null=True, blank=True)
    creada_por = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    creada_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'api_pausa_mesa'
        ordering = ['mesa', 'inicio', 'id']
        indexes = [models.Index(fields=['mesa', 'fin'])]

    def __str__(self):
        return f'Pausa {self.get_tipo_display()} de {self.mesa}'



class IncidenciaOrdenTipo(models.TextChoices):
    BASTIDORES = 'BASTIDORES', 'Orden de bastidores'
    SUPERIOR = 'SUPERIOR', 'Orden manual de la superior'


class IncidenciaOrden(models.Model):
    """Motivo que da la ferralla para cambiar un orden que fija Moden (acopio):
    el de los bastidores de un proyecto o, en orden manual, el de la cola de
    una mesa superior. Sin contar antes qué ha pasado no se puede cambiar, y
    Moden lo ve en el admin del proyecto. ``cambios`` cuenta los movimientos
    hechos con esta incidencia.

    BASTIDORES: ``proyecto`` es el del modal. SUPERIOR: ``grupo_mesas`` es la
    línea y ``proyecto`` el que estaba fabricando al contarla."""
    id = models.AutoField(primary_key=True)
    tipo = models.CharField(max_length=16, choices=IncidenciaOrdenTipo.choices, default=IncidenciaOrdenTipo.BASTIDORES)
    proyecto = models.ForeignKey(
        Proyecto, null=True, blank=True, on_delete=models.CASCADE, related_name='incidencias_orden',
    )
    grupo_mesas = models.ForeignKey(
        GrupoMesas, null=True, blank=True, on_delete=models.SET_NULL, related_name='incidencias_orden',
    )
    usuario = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    texto = models.TextField()
    creada_at = models.DateTimeField(default=timezone.now, db_index=True)
    cambios = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'api_incidencia_orden'
        ordering = ['-creada_at', '-id']
        verbose_name = 'incidencia de orden'
        verbose_name_plural = 'incidencias de orden'

    def __str__(self):
        return f'{self.get_tipo_display()} @ {self.creada_at:%d/%m %H:%M}'


def _hoja_incidencias_path(instance, filename):
    return f'incidencias/{instance.proyecto_id}/{filename}'


class HojaIncidencias(models.Model):
    """PDF escaneado de las hojas que firma el supervisor junto a las mesas al
    terminar cada modulo, con lo que haya pasado (una barra que no vino
    cortada, un zuncho que faltaba...). La ferralla lo sube desde la tarjeta
    del proyecto y Moden lo ve en el admin.

    Vive en media/incidencias/<proyecto>/ y solo lo sirve /media/ a staff y a
    la ferralla del proyecto (api/media_access.py); al archivar va al .zip y
    se borra, como el resto de ficheros (api/archivo.py)."""
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='hojas_incidencias')
    archivo = models.FileField(upload_to=_hoja_incidencias_path, max_length=500)
    nombre_original = models.CharField(max_length=255)
    tamano = models.PositiveIntegerField(default=0)
    subido_at = models.DateTimeField(default=timezone.now, db_index=True)
    subido_por = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        db_table = 'api_hoja_incidencias'
        ordering = ['-subido_at', '-id']
        verbose_name = 'hoja de incidencias'
        verbose_name_plural = 'hojas de incidencias'

    def __str__(self):
        return self.nombre_original


class AcopioCapacidad(models.Model):
    """Cuantos bastidores caben en el patio de una ferralla a partir de una
    fecha (posiciones en el suelo por alturas). Vale hasta la siguiente; antes
    de la primera, la primera. Sin ninguna, el acopio no limita el plan
    (api/acopio.py)."""
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='acopio_capacidades')
    desde = models.DateField()
    bastidores = models.PositiveIntegerField()

    class Meta:
        db_table = 'api_acopio_capacidad'
        ordering = ['usuario_id', 'desde']
        constraints = [
            models.UniqueConstraint(fields=['usuario', 'desde'], name='acopio_capacidad_unica_por_dia'),
        ]
        verbose_name = 'capacidad de acopio'
        verbose_name_plural = 'capacidades de acopio'

    def __str__(self):
        return f'{self.usuario_id} desde {self.desde}: {self.bastidores} bastidores'


class Camion(models.Model):
    """Un camion de un forjado: sale hacia la obra con ``bastidores`` (4 salvo
    el ultimo o uno compartido con la planta de al lado), en orden de bastidor.
    Sin ninguno guardado, el forjado sale en camiones de 4 repartidos en los
    dias antes del montaje (api/acopio.py); al cambiar uno se guardan todos.
    ``fecha`` vacia: el dia que le toca en ese reparto; con fecha, ese dia.
    ``enviado``: ya salio ese dia (lo marca la ferralla; por ahora tambien
    Moden, para los estudios)."""
    proyecto = models.ForeignKey(Proyecto, on_delete=models.CASCADE, related_name='camiones')
    orden = models.PositiveIntegerField()
    fecha = models.DateField(null=True, blank=True)
    bastidores = models.PositiveSmallIntegerField(default=4)
    enviado = models.BooleanField(default=False)
    enviado_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'api_camion'
        ordering = ['proyecto_id', 'orden']
        constraints = [
            models.UniqueConstraint(fields=['proyecto', 'orden'], name='camion_orden_unico_por_proyecto'),
        ]
        verbose_name = 'camion'
        verbose_name_plural = 'camiones'

    def __str__(self):
        return f'{self.proyecto_id} camion {self.orden}: {self.fecha} ({self.bastidores})'
