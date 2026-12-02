import os
from decimal import Decimal
from urllib.parse import urlsplit

from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework import serializers

from api.models import (
    Edificio, Proyecto, Modulo, Imagen, Mesa,
    ModuloQueue, ModuloQueueItem, MesaQueueItem, UserProfile, MesaQueueStatus,
    FotoFabricacion, GrupoMesas, GrupoMesasProyecto,
    DetalleModuloFase, GrupoBastidor, FerrallaContacto, FerrallaDireccion, Fase
)
from api.queue_sync import module_operational_state, module_reorderability
from api.module_features import module_has_sd
from api.planning import plan_ferralla, project_demand


class FerrallaContactoSerializer(serializers.ModelSerializer):
    class Meta:
        model = FerrallaContacto
        fields = ["id", "nombre", "cargo", "telefono", "email", "orden"]
        read_only_fields = ["id"]
        extra_kwargs = {
            "nombre": {"required": False, "allow_blank": True},
            "cargo": {"required": False, "allow_blank": True},
            "telefono": {"required": False, "allow_blank": True},
            "email": {"required": False, "allow_blank": True},
            "orden": {"required": False},
        }


class FerrallaDireccionSerializer(serializers.ModelSerializer):
    class Meta:
        model = FerrallaDireccion
        fields = ["id", "nombre", "direccion", "orden"]
        read_only_fields = ["id"]
        extra_kwargs = {
            "nombre": {"required": False, "allow_blank": True},
            "direccion": {"required": False, "allow_blank": True},
            "orden": {"required": False},
        }


class UserSerializer(serializers.HyperlinkedModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_blank=True)
    first_name = serializers.CharField(required=False, allow_blank=True)
    last_name = serializers.CharField(required=False, allow_blank=True)
    telefono = serializers.CharField(source='profile.telefono', required=False, allow_blank=True, allow_null=True)
    direccion = serializers.CharField(source='profile.direccion', required=False, allow_blank=True, allow_null=True)
    coordinador = serializers.CharField(source='profile.coordinador', required=False, allow_blank=True, allow_null=True)
    password_texto_plano = serializers.CharField(
        source='profile.password_texto_plano',
        required=False,
        allow_blank=True,
        allow_null=True,
    )
    bastidor_longitud_cm = serializers.DecimalField(
        source='profile.bastidor_longitud_cm',
        max_digits=6,
        decimal_places=2,
        required=False,
        min_value=Decimal('0.01'),
    )
    contactos = FerrallaContactoSerializer(many=True, required=False)
    direcciones = FerrallaDireccionSerializer(many=True, required=False)

    class Meta:
        model = User
        fields = [
            "id", "url", "username", "email", "password", "groups",
            "first_name", "last_name", "telefono", "direccion", "coordinador",
            "password_texto_plano", "bastidor_longitud_cm",
            "contactos", "direcciones",
        ]

    def _request_user_is_admin(self):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self._request_user_is_admin():
            data['password_texto_plano'] = None
        return data

    def _save_contactos(self, user, contactos_data):
        FerrallaContacto.objects.filter(user=user).delete()
        contactos = []
        for index, contacto in enumerate(contactos_data):
            contacto = dict(contacto)
            if not any((contacto.get(field) or '').strip() for field in ('nombre', 'cargo', 'telefono', 'email')):
                continue
            contacto['orden'] = contacto.get('orden', index)
            contactos.append(FerrallaContacto(user=user, **contacto))
        FerrallaContacto.objects.bulk_create(contactos)

    def _save_direcciones(self, user, direcciones_data):
        FerrallaDireccion.objects.filter(user=user).delete()
        direcciones = []
        for index, direccion in enumerate(direcciones_data):
            direccion = dict(direccion)
            if not any((direccion.get(field) or '').strip() for field in ('nombre', 'direccion')):
                continue
            direccion['orden'] = direccion.get('orden', index)
            direcciones.append(FerrallaDireccion(user=user, **direccion))
        FerrallaDireccion.objects.bulk_create(direcciones)

    def _sync_legacy_fields_from_lists(self, user):
        first_contacto = user.contactos.order_by('orden', 'id').first()
        first_direccion = user.direcciones.order_by('orden', 'id').first()

        profile_defaults = {
            'coordinador': first_contacto.nombre if first_contacto else '',
            'telefono': first_contacto.telefono if first_contacto else '',
            'direccion': first_direccion.direccion if first_direccion else '',
        }
        UserProfile.objects.update_or_create(user=user, defaults=profile_defaults)

        first_email = first_contacto.email if first_contacto else ''
        if user.email != first_email:
            user.email = first_email
            user.save(update_fields=['email'])

    def create(self, validated_data):
        password = validated_data.pop('password', None)
        profile_data = validated_data.pop('profile', {})
        contactos_data = validated_data.pop('contactos', None)
        direcciones_data = validated_data.pop('direcciones', None)
        telefono = profile_data.get('telefono')
        direccion = profile_data.get('direccion')
        coordinador = profile_data.get('coordinador')
        bastidor_longitud = profile_data.get('bastidor_longitud_cm')
        password_texto_plano = profile_data.get('password_texto_plano')

        user = super().create(validated_data)

        if password:
            user.set_password(password)
            user.save()

        profile_kwargs = {
            'telefono': telefono or '',
            'direccion': direccion or '',
            'coordinador': coordinador or '',
        }
        if self._request_user_is_admin():
            profile_kwargs['password_texto_plano'] = (
                password_texto_plano if password_texto_plano is not None else (password or '')
            )
        if bastidor_longitud is not None:
            profile_kwargs['bastidor_longitud_cm'] = bastidor_longitud
        UserProfile.objects.create(user=user, **profile_kwargs)

        if contactos_data is not None:
            self._save_contactos(user, contactos_data)
        if direcciones_data is not None:
            self._save_direcciones(user, direcciones_data)
        if contactos_data is not None or direcciones_data is not None:
            self._sync_legacy_fields_from_lists(user)

        return user

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        profile_data = validated_data.pop('profile', {})
        contactos_data = validated_data.pop('contactos', None)
        direcciones_data = validated_data.pop('direcciones', None)
        telefono = profile_data.get('telefono')
        direccion = profile_data.get('direccion')
        coordinador = profile_data.get('coordinador')
        bastidor_longitud = profile_data.get('bastidor_longitud_cm')
        password_texto_plano_provided = 'password_texto_plano' in profile_data
        password_texto_plano = profile_data.get('password_texto_plano')

        user = super().update(instance, validated_data)
        
        # Profile updates
        profile_defaults = {}
        if telefono is not None:
            profile_defaults['telefono'] = telefono
        if direccion is not None:
            profile_defaults['direccion'] = direccion
        if coordinador is not None:
            profile_defaults['coordinador'] = coordinador
        if bastidor_longitud is not None:
            profile_defaults['bastidor_longitud_cm'] = bastidor_longitud

        # Password handling
        if password:
            user.set_password(password)
            user.save()

        if self._request_user_is_admin():
            if password_texto_plano_provided:
                profile_defaults['password_texto_plano'] = password_texto_plano or ''
            elif password:
                profile_defaults['password_texto_plano'] = password
            
        if profile_defaults:
            UserProfile.objects.update_or_create(
                user=user,
                defaults=profile_defaults
            )

        if contactos_data is not None:
            self._save_contactos(user, contactos_data)
        if direcciones_data is not None:
            self._save_direcciones(user, direcciones_data)
        if contactos_data is not None or direcciones_data is not None:
            self._sync_legacy_fields_from_lists(user)

        return user


# =============================================================================
# CORE SERIALIZERS
# =============================================================================
class ProyectoSerializer(serializers.HyperlinkedModelSerializer):
    planificacion = serializers.SerializerMethodField()
    usuario_nombre = serializers.ReadOnlyField(source='usuario.username')
    archivado_por_nombre = serializers.SerializerMethodField()
    edificio = serializers.PrimaryKeyRelatedField(
        queryset=Edificio.objects.all(), allow_null=True, required=False,
    )
    edificio_nombre = serializers.ReadOnlyField(source='edificio.nombre')
    planta_etiqueta = serializers.ReadOnlyField()
    orden_planta = serializers.ReadOnlyField()
    # Se marca con true/false; la fecha la pone el servidor.
    montaje_realizado = serializers.BooleanField(required=False, write_only=True)
    grupos_count = serializers.SerializerMethodField()
    modulos_count = serializers.SerializerMethodField()
    modulos_completados = serializers.SerializerMethodField()
    modulos_completados_hoy = serializers.SerializerMethodField()
    # Progreso de la lista de control (api/office.py); alimenta la barra del
    # detalle sin una peticion extra.
    checks_total = serializers.SerializerMethodField()
    checks_completados = serializers.SerializerMethodField()
    checks_bloqueantes_pendientes = serializers.SerializerMethodField()
    # Los pasos uno a uno, para el listado de la oficina (a la ferralla no le llegan).
    checks_resumen = serializers.SerializerMethodField()
    produccion_bloqueada = serializers.SerializerMethodField()
    datos_tecnicos_archivo = serializers.SerializerMethodField()
    bastidor_longitud_cm = serializers.SerializerMethodField()
    # Enciende el boton de elementos sueltos del dashboard (api/elementos_sueltos.py).
    elementos_sueltos_disponible = serializers.SerializerMethodField()
    # Enciende el boton del plano: la base tecnica trae la losa y los encajes (api/plano.py).
    plano_disponible = serializers.SerializerMethodField()
    # Hojas de incidencias escaneadas (api/models.py HojaIncidencias): el numero
    # en la tarjeta y la ultima subida en el listado del admin.
    hojas_incidencias_count = serializers.SerializerMethodField()
    hojas_incidencias_ultima = serializers.SerializerMethodField()

    class Meta:
        model = Proyecto
        fields = [
            "id", "url", "nombre", "usuario", "usuario_nombre",
            "fecha_montaje", "planificacion", "modulos_previstos",
            "fecha_montaje_obra", "fecha_montaje_obra_anterior", "fecha_montaje_obra_cambiada_at",
            "aceptado_por_ferralla_at", "fantasma",
            "bastidor_longitud_cm", "peso_maximo_grua_kg", "datos_tecnicos_importados",
            "datos_tecnicos_archivo", "datos_tecnicos_actualizados_at",
            "plano_archivo", "plano_disponible", "despiece_archivo",
            "elementos_sueltos_archivo", "elementos_sueltos_disponible", "peso_elementos_sueltos_kg",
            "etiquetas_archivo", "resumen_kilos_archivo",
            "estrategia_bastidor",
            "grupos_count", "modulos_count", "modulos_completados",
            "modulos_completados_hoy", "checks_total", "checks_completados",
            "checks_bloqueantes_pendientes", "checks_resumen", "produccion_bloqueada",
            "archivado_at", "archivado_por_nombre",
            "edificio", "edificio_nombre", "planta_tipo", "planta_numero",
            "planta_etiqueta", "orden_planta",
            "pastilla", "pastilla_orden", "metros_cuadrados", "oculto_planificacion",
            "montaje_realizado", "montaje_realizado_at",
            "hojas_incidencias_count", "hojas_incidencias_ultima",
        ]
        extra_kwargs = {
            'usuario': {'required': False, 'allow_null': True},
            'datos_tecnicos_importados': {'read_only': True},
            'archivado_at': {'read_only': True},
            'montaje_realizado_at': {'read_only': True},
            'fecha_montaje_obra_anterior': {'read_only': True},
            'fecha_montaje_obra_cambiada_at': {'read_only': True},
            'aceptado_por_ferralla_at': {'read_only': True},
            # Sale de la base tecnica al importarla.
            'peso_elementos_sueltos_kg': {'read_only': True},
            # Ya no se sube: los elementos sueltos vienen en el despiece.
            'elementos_sueltos_archivo': {'read_only': True},
        }

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # DRF renders FileFields as absolute URLs on the backend host. The
        # browser must fetch media through the frontend's nginx (same origin)
        # so the /media/ auth cookie travels with the request, so keep the
        # path only. Also removes the http/https mixed-content edge case.
        for field in ('plano_archivo', 'despiece_archivo', 'elementos_sueltos_archivo',
                      'etiquetas_archivo', 'resumen_kilos_archivo'):
            value = data.get(field)
            if isinstance(value, str) and '://' in value:
                data[field] = urlsplit(value).path
        return data

    def get_datos_tecnicos_archivo(self, obj):
        if not obj.fichero_datos_tecnicos:
            return None
        return os.path.basename(obj.fichero_datos_tecnicos.name)

    def get_bastidor_longitud_cm(self, obj):
        return obj.bastidor_longitud_efectiva_cm

    def get_elementos_sueltos_disponible(self, obj):
        from api.elementos_sueltos import fuente
        return fuente(obj)[0] is not None

    def get_plano_disponible(self, obj):
        from api.plano import tiene_plano
        return tiene_plano(obj)

    def get_hojas_incidencias_count(self, obj):
        valor = getattr(obj, '_hojas_incidencias', None)
        return valor if valor is not None else obj.hojas_incidencias.count()

    def get_hojas_incidencias_ultima(self, obj):
        if hasattr(obj, '_hojas_incidencias_ultima'):
            return obj._hojas_incidencias_ultima
        ultima = obj.hojas_incidencias.order_by('-subido_at').first()
        return ultima.subido_at if ultima else None

    def get_archivado_por_nombre(self, obj):
        usuario = obj.archivado_por
        return (usuario.get_full_name() or usuario.username) if usuario else None

    def get_planificacion(self, obj):
        if obj.usuario_id is None or obj.archivado_at:
            return project_demand(obj)
        # Un plan por ferralla y peticion: en la lista todos sus proyectos lo
        # comparten. Un fantasma, con los demas fantasmas de su ferralla.
        planes = self.context.setdefault('_planes_ferralla', {})
        clave = (obj.usuario_id, obj.fantasma)
        plan = planes.get(clave)
        if plan is None or obj.pk not in plan['proyectos']:
            plan = planes[clave] = plan_ferralla(obj.usuario_id, override=obj, con_fantasmas=obj.fantasma)
        return plan['proyectos'][obj.pk]

    def validate(self, attrs):
        if 'dias_produccion' in self.initial_data:
            raise serializers.ValidationError({
                'dias_produccion': 'Los dias de trabajo se configuran en la ferralla, no en el proyecto.',
            })
        user = getattr(self.context.get('request'), 'user', None)
        if user and not (user.is_staff or user.is_superuser):
            if 'fecha_montaje' in attrs:
                raise serializers.ValidationError('Solo administracion puede fijar el plazo de montaje.')
            if 'modulos_previstos' in attrs:
                raise serializers.ValidationError('Solo administracion puede fijar los modulos previstos.')
            if {'edificio', 'planta_tipo', 'planta_numero', 'pastilla', 'pastilla_orden', 'metros_cuadrados'} & set(attrs):
                raise serializers.ValidationError('Solo administracion puede fijar el edificio y la planta.')
            if 'oculto_planificacion' in attrs:
                raise serializers.ValidationError('Solo administracion decide que sale en su planificacion.')
            if 'montaje_realizado' in attrs:
                raise serializers.ValidationError('Solo administracion puede marcar el montaje como hecho.')
            if 'fantasma' in attrs:
                raise serializers.ValidationError('Solo administracion puede cambiar el estado del proyecto.')
        # Fantasma: un proyecto que Moden simula sobre una ferralla, que aun no
        # lo ha visto. Una vez aceptado ya es trabajo suyo.
        fantasma = attrs['fantasma'] if 'fantasma' in attrs else getattr(self.instance, 'fantasma', False)
        if fantasma:
            usuario = attrs['usuario'] if 'usuario' in attrs else getattr(self.instance, 'usuario', None)
            if usuario is None or usuario.is_staff or usuario.is_superuser:
                raise serializers.ValidationError({'fantasma': 'Un proyecto en estudio necesita la ferralla en la que se simula.'})
            if self.instance is not None and not self.instance.fantasma and self.instance.aceptado_por_ferralla_at:
                raise serializers.ValidationError({'fantasma': 'La ferralla ya lo ha aceptado: no puede volver a estudio.'})
        if 'montaje_realizado' in attrs:
            # Volver a marcarlo no cambia el dia en que se hizo.
            hecho = getattr(self.instance, 'montaje_realizado_at', None)
            attrs['montaje_realizado_at'] = (hecho or timezone.now()) if attrs.pop('montaje_realizado') else None
        # Un edificio es de una sola ferralla.
        if attrs.get('edificio') is not None:
            usuario = attrs['usuario'] if 'usuario' in attrs else getattr(self.instance, 'usuario', None)
            if attrs['edificio'].usuario_id != getattr(usuario, 'id', None):
                raise serializers.ValidationError({'edificio': 'Ese edificio es de otra ferralla.'})
        if 'planta_tipo' in attrs and not attrs['planta_tipo']:
            attrs['planta_numero'] = None
        return attrs

    @staticmethod
    def _validate_pdf(value, label):
        if value and os.path.splitext(value.name)[1].lower() != '.pdf':
            raise serializers.ValidationError(f'El {label} debe ser un archivo PDF.')
        return value

    def validate_plano_archivo(self, value):
        return self._validate_pdf(value, 'plano')

    def validate_despiece_archivo(self, value):
        from api.elementos_sueltos import es_excel
        if value and not es_excel(value):
            raise serializers.ValidationError('El despiece debe ser un Excel (.xlsx).')
        return value

    def validate_resumen_kilos_archivo(self, value):
        from api.elementos_sueltos import es_excel
        if value and not es_excel(value):
            raise serializers.ValidationError('El resumen de kilos debe ser un Excel (.xlsx).')
        return value

    def get_grupos_count(self, obj):
        return getattr(obj, '_grupos_count', None) or obj.grupos_bastidor.count()

    def get_modulos_count(self, obj):
        return getattr(obj, '_modulos_count', None) or obj.modulos.count()

    def get_modulos_completados(self, obj):
        cached = getattr(obj, '_modulos_completados', None)
        if cached is not None:
            return cached
        return obj.modulos.filter(estado__in=['COMPLETADO', 'CERRADO']).count()

    def get_checks_total(self, obj):
        cached = getattr(obj, '_checks_total', None)
        return cached if cached is not None else obj.checks.count()

    def get_checks_completados(self, obj):
        cached = getattr(obj, '_checks_completados', None)
        return cached if cached is not None else obj.checks.filter(completado=True).count()

    def get_checks_resumen(self, obj):
        """Los pasos de la lista de control en su orden, para verlos de un vistazo en el listado."""
        request = self.context.get('request')
        usuario = getattr(request, 'user', None)
        if not (usuario and (usuario.is_staff or usuario.is_superuser)):
            return None
        return [
            {
                'id': check.id,
                'definicion': check.definicion_id,
                'titulo': check.titulo,
                'orden': check.orden,
                'completado': check.completado,
                'fecha_limite': check.fecha_limite.isoformat() if check.fecha_limite else None,
                'completado_at': check.completado_at.isoformat() if check.completado_at else None,
            }
            for check in obj.checks.all()
        ]

    def get_checks_bloqueantes_pendientes(self, obj):
        cached = getattr(obj, '_checks_bloqueantes_pendientes', None)
        if cached is not None:
            return cached
        return obj.checks.filter(bloquea_produccion=True, completado=False).count()

    def get_produccion_bloqueada(self, obj):
        return self.get_checks_bloqueantes_pendientes(obj) > 0

    def get_modulos_completados_hoy(self, obj):
        from django.utils import timezone
        today = timezone.localdate()
        current_tz = timezone.get_current_timezone()
        from datetime import timedelta, datetime
        start = timezone.make_aware(datetime.combine(today, datetime.min.time()), current_tz)
        end = timezone.make_aware(datetime.combine(today + timedelta(days=1), datetime.min.time()), current_tz)
        return obj.modulos.filter(
            completado_at__isnull=False,
            completado_at__gte=start,
            completado_at__lt=end,
        ).count()


class ModuloSerializer(serializers.ModelSerializer):
    fotos_count = serializers.SerializerMethodField()
    detalles_fase = serializers.SerializerMethodField()
    estado_operativo = serializers.SerializerMethodField()

    class Meta:
        model = Modulo
        fields = [
            "id", "nombre", "ancho_cm", "tipo_modulo", "proyecto", "grupo_bastidor",
            "inferior_hecho", "superior_hecho", "estado",
            "estado_operativo",
            "completado_at", "cerrado", "cerrado_at", "cerrado_by",
            "inferior_completado_at", "superior_completado_at",
            "codigos_color", "fotos_count", "detalles_fase"
        ]
        read_only_fields = ["completado_at", "cerrado_at", "grupo_bastidor", "inferior_completado_at", "superior_completado_at"]

    def get_fotos_count(self, obj):
        if hasattr(obj, '_fotos_count'):
            return obj._fotos_count
        return obj.fotos_fabricacion.count()

    def get_estado_operativo(self, obj):
        return module_operational_state(obj)

    def get_detalles_fase(self, obj):
        detalles = getattr(obj, '_prefetched_objects_cache', {}).get('detalles_fase')
        if detalles is None:
            detalles = obj.detalles_fase.all()
        return DetalleModuloFaseSerializer(detalles, many=True).data


class FaseModuloSerializer(serializers.Serializer):
    fase = serializers.ChoiceField(choices=Fase.choices)


class GrupoBastidorSerializer(serializers.ModelSerializer):
    modulos = serializers.SerializerMethodField()
    etiqueta = serializers.CharField(read_only=True)
    es_division = serializers.BooleanField(read_only=True)
    dividido = serializers.SerializerMethodField()
    mesa_actual = serializers.SerializerMethodField()
    mesa_prevista = serializers.SerializerMethodField()
    division_prevista = serializers.SerializerMethodField()
    en_espera = serializers.BooleanField(read_only=True)
    longitud_total_cm = serializers.SerializerMethodField()
    capacidad_cm = serializers.SerializerMethodField()
    peso_total_kg = serializers.SerializerMethodField()
    capacidad_peso_kg = serializers.SerializerMethodField()
    peso_desconocido = serializers.SerializerMethodField()
    overflow_longitud = serializers.SerializerMethodField()
    overflow_peso = serializers.SerializerMethodField()
    overflow = serializers.SerializerMethodField()

    class Meta:
        model = GrupoBastidor
        fields = [
            "id", "proyecto", "indice", "nombre", "created_at",
            "sufijo", "dividido_de", "etiqueta", "es_division", "dividido",
            "mesa_preferida", "mesa_actual", "mesa_prevista", "division_prevista", "en_espera",
            "modulos", "longitud_total_cm", "capacidad_cm",
            "peso_total_kg", "capacidad_peso_kg", "peso_desconocido",
            "overflow_longitud", "overflow_peso", "overflow",
        ]
        read_only_fields = ["created_at", "proyecto", "sufijo", "dividido_de", "mesa_preferida"]

    def get_mesa_actual(self, obj):
        """Mesa inferior donde se fabrica (o se fabrico) el bastidor.

        La fijada por la ferralla manda; si no, la mesa con mas inferiores
        activos, luego con mas hechos, luego la mas reciente. None si el
        bastidor aun no ha pasado por ninguna mesa.
        """
        if obj.mesa_preferida_id is not None:
            return obj.mesa_preferida_id
        puntuacion = {}
        for m in obj.modulos.all():
            for item in getattr(m, 'inferior_queue_items', []):
                mesa = item.mesa
                if mesa.tipo != 'INFERIOR' or not mesa.activa:
                    continue
                activos, hechos, ultimo = puntuacion.get(mesa.id, (0, 0, 0))
                momento = item.done_at or item.assigned_at
                ultimo = max(ultimo, momento.timestamp() if momento else 0)
                if item.status == 'HECHO':
                    hechos += 1
                else:
                    activos += 1
                puntuacion[mesa.id] = (activos, hechos, ultimo)
        if not puntuacion:
            return None
        return max(puntuacion, key=lambda mesa_id: puntuacion[mesa_id])

    def _prevision(self, obj):
        return (self.context.get('prevision_bastidores') or {}).get(obj.id) or {}

    def get_mesa_prevista(self, obj):
        """Mesa inferior que le daria el reparto de Moden si el proyecto
        entrara ahora en la linea (contexto ``prevision_bastidores``). None
        si no se ha calculado o el bastidor no entra en el plan."""
        return self._prevision(obj).get('mesa')

    def get_division_prevista(self, obj):
        """Si al entrar en la linea este ultimo bastidor se dividira entre las
        mesas para que acaben a la vez: [{mesa, modulos, etiqueta}] por
        parte, la raiz primero. None si no."""
        return self._prevision(obj).get('partes')

    def get_dividido(self, obj):
        """True en un bastidor raiz que tiene partes de fabricacion."""
        if obj.dividido_de_id is not None:
            return False
        divisiones = getattr(obj, '_prefetched_objects_cache', {}).get('divisiones')
        if divisiones is not None:
            return len(divisiones) > 0
        return obj.divisiones.exists()

    def _natural_key(self, nombre):
        import re as _re
        parts = _re.split(r'(\d+)', nombre or '')
        return [int(p) if p.isdigit() else p for p in parts]

    def get_modulos(self, obj):
        # Orden manual (orden_intra) con nombre natural como desempate.
        # Modulos sin orden_intra asignado (=0) caen al inicio en orden
        # natural — solo deberian existir en bastidores antiguos previos
        # al backfill o si la migracion fallo.
        modulos = sorted(
            obj.modulos.all(),
            key=lambda m: (m.orden_intra or 0, self._natural_key(m.nombre)),
        )
        serialized = []
        for m in modulos:
            showing_items = getattr(m, "reorder_showing_items", [])
            movible, motivo_bloqueo = module_reorderability(
                m,
                showing_items=showing_items,
            )
            fases_en_curso = {
                item.fase
                for item in showing_items
            }
            serialized.append({
                "id": m.id,
                "nombre": m.nombre,
                "ancho_cm": m.ancho_cm,
                "tipo_modulo": m.tipo_modulo,
                "estado": m.estado,
                "estado_operativo": module_operational_state(
                    m,
                    showing_items=showing_items,
                ),
                "inferior_hecho": m.inferior_hecho,
                "superior_hecho": m.superior_hecho,
                "completado_at": m.completado_at,
                "inferior_completado_at": m.inferior_completado_at,
                "superior_completado_at": m.superior_completado_at,
                "inferior_en_curso": Fase.INFERIOR in fases_en_curso,
                "superior_en_curso": Fase.SUPERIOR in fases_en_curso,
                "cerrado": m.cerrado,
                "fotos_count": m.fotos_fabricacion.count(),
                "tiene_sd": module_has_sd(m),
                "movible": movible,
                "motivo_bloqueo": motivo_bloqueo,
            })
        return serialized

    def get_longitud_total_cm(self, obj):
        from decimal import Decimal, InvalidOperation
        total = Decimal('0')
        for m in obj.modulos.all():
            if m.ancho_cm in [None, '']:
                continue
            try:
                total += Decimal(m.ancho_cm)
            except (TypeError, InvalidOperation):
                continue
        return float(total)

    def get_capacidad_cm(self, obj):
        from decimal import Decimal, InvalidOperation
        try:
            return float(Decimal(obj.proyecto.bastidor_longitud_efectiva_cm))
        except (TypeError, InvalidOperation, AttributeError):
            return 114.0

    @staticmethod
    def _module_weights(obj):
        return [module.peso_total_kg for module in obj.modulos.all()]

    def get_peso_total_kg(self, obj):
        return float(sum(
            (weight for weight in self._module_weights(obj) if weight is not None),
            Decimal('0'),
        ))

    def get_capacidad_peso_kg(self, obj):
        value = obj.proyecto.peso_maximo_grua_kg
        return float(value) if value is not None else None

    def get_peso_desconocido(self, obj):
        return any(weight is None for weight in self._module_weights(obj))

    def get_overflow_longitud(self, obj):
        return self.get_longitud_total_cm(obj) > self.get_capacidad_cm(obj)

    def get_overflow_peso(self, obj):
        capacity = self.get_capacidad_peso_kg(obj)
        if capacity is None:
            return False
        return self.get_peso_total_kg(obj) > capacity

    def get_overflow(self, obj):
        return self.get_overflow_longitud(obj) or self.get_overflow_peso(obj)


class DetalleModuloFaseSerializer(serializers.ModelSerializer):
    capacidad_bastidor = serializers.IntegerField(read_only=True)
    peso_total_kg = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = DetalleModuloFase
        fields = [
            "id", "modulo", "fase",
            "espesor_cm",
            "peso_malla_inicial_kg", "peso_malla_final_kg", "peso_malla_manual_kg", "desperdicio_kg",
            "cantidad_cortes",
            "cantidad_refuerzos", "peso_refuerzos_kg", "metros_refuerzos",
            "cantidad_zunchos", "peso_zunchos_kg", "metros_zunchos",
            "cantidad_separadores", "peso_separadores_kg", "metros_separadores",
            "cantidad_punzos", "peso_punzos_kg", "metros_punzos",
            "dificultad_fabricacion",
            "observaciones",
            "capacidad_bastidor", "peso_total_kg",
            "created_at", "updated_at"
        ]
        read_only_fields = ["created_at", "updated_at", "capacidad_bastidor", "peso_total_kg"]


class ImagenSerializer(serializers.HyperlinkedModelSerializer):
    src = serializers.CharField(source='url', read_only=True)
    nombre = serializers.SerializerMethodField()
    archivo_nombre = serializers.SerializerMethodField()
    
    class Meta:
        model = Imagen
        fields = [
            "id", "url", "src", "url_monitor", "monitor_nombre", "nombre", "archivo_nombre", "modulo",
            "fase", "orden", "version", "status", "activo", "checksum"
        ]

    monitor_nombre = serializers.SerializerMethodField()

    def get_monitor_nombre(self, obj):
        return os.path.basename(obj.url_monitor) if obj.url_monitor else None

    def get_nombre(self, obj):
        # Format: INF-001-MOD-A1
        fase_pref = "INF" if obj.fase == "INFERIOR" else "SUP"
        modulo_nombre = obj.modulo.nombre if obj.modulo else "UNKNOWN"
        return f"{fase_pref}-{obj.orden:03d}-{modulo_nombre}"

    def get_archivo_nombre(self, obj):
        return os.path.basename(obj.url or '')


class FotoFabricacionSerializer(serializers.ModelSerializer):
    modulo_nombre = serializers.CharField(source='modulo.nombre', read_only=True)
    proyecto_id = serializers.SerializerMethodField()
    mesa_nombre = serializers.CharField(source='mesa.nombre', read_only=True, allow_null=True)
    fase_label = serializers.SerializerMethodField()

    class Meta:
        model = FotoFabricacion
        fields = [
            "id", "modulo", "modulo_nombre", "proyecto_id",
            "mesa", "mesa_nombre",
            "fase", "fase_label", "paso", "imagen_referencia",
            "url", "capturada_at", "updated_at",
            "filename_original", "file_size",
            "check_result", "check_detail",
        ]
        read_only_fields = ["capturada_at", "updated_at", "url", "file_size"]

    def get_fase_label(self, obj):
        return "INF" if obj.fase == "INFERIOR" else "SUP"

    def get_proyecto_id(self, obj):
        if obj.modulo:
            return obj.modulo.proyecto_id
        return None


class MesaSerializer(serializers.HyperlinkedModelSerializer):
    usuario = serializers.PrimaryKeyRelatedField(queryset=User.objects.all())
    grupo = serializers.PrimaryKeyRelatedField(queryset=GrupoMesas.objects.all(), allow_null=True, required=False)
    imagen = ImagenSerializer(source='imagen_actual', read_only=True)
    is_linked = serializers.SerializerMethodField()
    # Pausa de Moden (api/pausas.py): solo lectura, la ferralla no la quita.
    pausa = serializers.SerializerMethodField()

    class Meta:
        model = Mesa
        fields = [
            "id", "url", "nombre", "usuario",
            "grupo", "tipo", "indice", "activa",
            "imagen_actual", "ultima_actualizacion", "imagen",
            "locked", "blackout", "last_seen", "is_linked",
            "capture_service_online", "camera_sharpness", "check_overlay",
            "mapper_enabled", "current_image_index", "calibration_json", "pausa",
        ]

    def get_is_linked(self, obj):
        """Returns True if a device is linked to this Mesa."""
        return bool(obj.device_token_hash)

    def get_pausa(self, obj):
        from api.pausas import pausa_activa
        return pausa_activa(obj)


# =============================================================================
# QUEUE SERIALIZERS
# =============================================================================
class ModuloQueueSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModuloQueue
        fields = ["id", "proyecto", "created_at", "created_by", "activa"]
        read_only_fields = ["created_at"]


class MesaResumenGrupoSerializer(serializers.ModelSerializer):
    is_linked = serializers.SerializerMethodField()
    pausa = serializers.SerializerMethodField()

    class Meta:
        model = Mesa
        fields = [
            "id", "nombre", "tipo", "indice", "activa", "is_linked",
            "last_seen", "capture_service_online", "camera_sharpness", "pausa",
        ]

    def get_is_linked(self, obj):
        return bool(obj.device_token_hash)

    def get_pausa(self, obj):
        from api.pausas import pausa_activa
        return pausa_activa(obj)


class GrupoMesasProyectoSerializer(serializers.ModelSerializer):
    proyecto_nombre = serializers.CharField(source='proyecto.nombre', read_only=True)

    class Meta:
        model = GrupoMesasProyecto
        fields = ["id", "proyecto", "proyecto_nombre", "orden"]
        read_only_fields = ["id", "proyecto_nombre"]


class GrupoMesasSerializer(serializers.ModelSerializer):
    mesas = MesaResumenGrupoSerializer(many=True, read_only=True)
    proyectos_cola = serializers.SerializerMethodField()

    class Meta:
        model = GrupoMesas
        fields = [
            "id", "nombre", "usuario",
            "proyecto_actual", "proyectos_cola",
            "estrategia_cola_superior",
            "activa", "created_at", "mesas", "estrategia_cola_superior_previa",
        ]
        read_only_fields = ["created_at", "mesas", "proyectos_cola", "estrategia_cola_superior_previa"]
        extra_kwargs = {
            "usuario": {"required": False},
            "proyecto_actual": {"required": False, "allow_null": True},
        }

    def get_proyectos_cola(self, obj):
        entries = getattr(obj, '_prefetched_objects_cache', {}).get('proyectos_cola')
        if entries is None:
            entries = obj.proyectos_cola.select_related('proyecto').order_by('orden', 'id')
        return GrupoMesasProyectoSerializer(entries, many=True).data


class ModuloQueueItemSerializer(serializers.ModelSerializer):
    modulo_nombre = serializers.CharField(source='modulo.nombre', read_only=True)
    
    class Meta:
        model = ModuloQueueItem
        fields = [
            "id", "queue", "modulo", "modulo_nombre",
            "position", "added_by", "created_at"
        ]
        read_only_fields = ["created_at"]


class MesaQueueItemSerializer(serializers.ModelSerializer):
    modulo_nombre = serializers.CharField(source='modulo.nombre', read_only=True)
    imagen_url = serializers.CharField(source='imagen.url', read_only=True)
    mesa_nombre = serializers.CharField(source='mesa.nombre', read_only=True)
    modulo_proyecto_id = serializers.SerializerMethodField()
    modulo_proyecto_nombre = serializers.CharField(
        source='modulo.proyecto.nombre', read_only=True, default=''
    )
    grupo_bastidor_indice = serializers.IntegerField(
        source='modulo.grupo_bastidor.indice', read_only=True, default=None
    )
    grupo_bastidor_nombre = serializers.CharField(
        source='modulo.grupo_bastidor.nombre', read_only=True, default=''
    )
    grupo_bastidor_sufijo = serializers.CharField(
        source='modulo.grupo_bastidor.sufijo', read_only=True, default=''
    )
    dificultad = serializers.SerializerMethodField()
    current_image_index = serializers.IntegerField(
        source='mesa.current_image_index', read_only=True
    )
    imagenes_total = serializers.SerializerMethodField()

    class Meta:
        model = MesaQueueItem
        fields = [
            "id", "mesa", "mesa_nombre",
            "modulo", "modulo_nombre",
            "modulo_proyecto_id", "modulo_proyecto_nombre",
            "fase", "imagen", "imagen_url",
            "position", "plan_group_index",
            "grupo_bastidor_indice", "grupo_bastidor_nombre", "grupo_bastidor_sufijo",
            "status", "dificultad", "current_image_index", "imagenes_total",
            "assigned_by", "assigned_at",
            "done_by", "done_at"
        ]
        read_only_fields = ["assigned_at", "done_at"]
        validators = []

    def get_dificultad(self, obj):
        """Normalized dificultad (100 = ferralla average) of the DetalleModuloFase
        matching this queue item's modulo+fase, or None if not available."""
        if obj.modulo is None:
            return None
        detalle = None
        cached = getattr(obj.modulo, '_prefetched_objects_cache', {}).get('detalles_fase')
        candidates = cached if cached is not None else obj.modulo.detalles_fase.all()
        for d in candidates:
            if d.fase == obj.fase:
                detalle = d
                break
        if detalle is None:
            return None
        from api.views import _compute_dificultad
        raw = _compute_dificultad(detalle)
        scale = self.context.get('dificultad_scale', 1.0)
        return round(raw * scale, 1)

    def get_imagenes_total(self, obj):
        cached = getattr(obj.modulo, 'queue_active_images', None)
        if cached is not None:
            return sum(1 for imagen in cached if imagen.fase == obj.fase)
        return obj.modulo.imagenes.filter(fase=obj.fase, activo=True).count()

    def validate(self, data):
        """
        Validate that imagen belongs to the same modulo and fase.
        """
        imagen = data.get('imagen')
        modulo = data.get('modulo')
        fase = data.get('fase')
        
        if imagen and modulo and imagen.modulo_id != modulo.id:
            raise serializers.ValidationError({
                'imagen': f"Imagen no pertenece al módulo {modulo.nombre}"
            })
        
        if imagen and fase and imagen.fase != fase:
            raise serializers.ValidationError({
                'imagen': f"Imagen es fase {imagen.fase}, no {fase}"
            })

        # Resolve effective values for create and partial update.
        instance = getattr(self, 'instance', None)
        effective_modulo = modulo or (instance.modulo if instance else None)
        effective_fase = fase or (instance.fase if instance else None)
        effective_status = data.get('status') or (instance.status if instance else MesaQueueStatus.EN_COLA)
        new_mesa = data.get('mesa')

        # Business rule: the item currently showing cannot be moved to another mesa.
        if (
            instance
            and instance.status == MesaQueueStatus.MOSTRANDO
            and new_mesa
            and new_mesa.id != instance.mesa_id
        ):
            raise serializers.ValidationError(
                "No se puede mover entre mesas un item con estado MOSTRANDO"
            )

        # Keep only one active assignment for the same module phase.
        if (
            effective_modulo
            and effective_fase
            and effective_status in [MesaQueueStatus.EN_COLA, MesaQueueStatus.MOSTRANDO]
        ):
            conflict_qs = MesaQueueItem.objects.select_related('mesa').filter(
                modulo=effective_modulo,
                fase=effective_fase,
                status__in=[MesaQueueStatus.EN_COLA, MesaQueueStatus.MOSTRANDO],
            )
            if instance:
                conflict_qs = conflict_qs.exclude(pk=instance.pk)
            conflict = conflict_qs.first()
            if conflict:
                raise serializers.ValidationError(
                    f"Esta fase ya esta asignada a {conflict.mesa.nombre}"
                )
            
        return data

    def update(self, instance, validated_data):
        """Persist partial updates using update_fields to avoid unrelated full-save side effects."""
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        if validated_data:
            instance.save(update_fields=list(validated_data.keys()))
        else:
            instance.save()
        return instance

    def get_modulo_proyecto_id(self, obj):
        return obj.modulo.proyecto_id if obj.modulo_id else None

# =============================================================================
# DEVICE PAIRING SERIALIZERS
# =============================================================================
class DeviceInitSerializer(serializers.Serializer):
    mesa_id = serializers.IntegerField(required=False)

class DevicePairSerializer(serializers.Serializer):
    mesa_id = serializers.IntegerField(required=True)
    pairing_code = serializers.CharField(required=True)

class DeviceHeartbeatSerializer(serializers.Serializer):
    current_item_id = serializers.IntegerField(required=False, allow_null=True)
    mode = serializers.CharField(required=False, allow_blank=True)
    player_version = serializers.CharField(required=False, allow_blank=True)
    last_error = serializers.CharField(required=False, allow_blank=True)
    capture_service_online = serializers.BooleanField(required=False, allow_null=True)
    camera_sharpness = serializers.ChoiceField(
        required=False, allow_blank=True, allow_null=True,
        choices=['ok', 'warning', 'blurry', 'unknown'],
    )


CAPTURE_DAY_CHOICES = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']


class MesaCaptureRotationSerializer(serializers.Serializer):
    mesa_id = serializers.IntegerField(min_value=1)
    image_rotation = serializers.ChoiceField(choices=[0, 90, 180, 270])


class HorarioDiaSerializer(serializers.Serializer):
    day = serializers.ChoiceField(choices=CAPTURE_DAY_CHOICES)
    start_time = serializers.TimeField(input_formats=['%H:%M', '%H:%M:%S'], format='%H:%M')
    end_time = serializers.TimeField(input_formats=['%H:%M', '%H:%M:%S'], format='%H:%M')

    def validate(self, attrs):
        if attrs['end_time'] <= attrs['start_time']:
            raise serializers.ValidationError('La hora de fin tiene que ser posterior a la de inicio.')
        return attrs


class TurnoDiaSerializer(serializers.Serializer):
    """Jornada de un turno un dia; si acaba antes de empezar, cruza la medianoche."""
    day = serializers.ChoiceField(choices=CAPTURE_DAY_CHOICES)
    start_time = serializers.TimeField(input_formats=['%H:%M', '%H:%M:%S'], format='%H:%M')
    end_time = serializers.TimeField(input_formats=['%H:%M', '%H:%M:%S'], format='%H:%M')

    def validate(self, attrs):
        if attrs['end_time'] == attrs['start_time']:
            raise serializers.ValidationError('El turno tiene que durar algo: pon horas distintas de inicio y fin.')
        return attrs


class TurnoSerializer(serializers.Serializer):
    nombre = serializers.CharField(max_length=40)
    activo = serializers.BooleanField(default=True)
    horario = TurnoDiaSerializer(many=True)
    # Personas fijas del turno, para los kilos por hora-hombre.
    personas = serializers.IntegerField(min_value=0, required=False, default=0)

    def validate(self, attrs):
        dias = [item['day'] for item in attrs['horario']]
        if len(dias) != len(set(dias)):
            raise serializers.ValidationError({'horario': 'Hay dias repetidos en el turno.'})
        return attrs


class FerrallaCaptureConfigSerializer(serializers.Serializer):
    """Jornada de la ferralla. ``turnos`` (cada uno con su jornada por dia)
    es la forma nueva; ``horario`` (una jornada por dia) y el trio
    ``active_days``/``start_time``/``end_time`` se aceptan por compatibilidad."""
    turnos = TurnoSerializer(many=True, required=False)
    horario = HorarioDiaSerializer(many=True, required=False)
    active_days = serializers.ListField(
        child=serializers.ChoiceField(choices=CAPTURE_DAY_CHOICES),
        allow_empty=False,
        required=False,
    )
    start_time = serializers.TimeField(
        input_formats=['%H:%M', '%H:%M:%S'],
        format='%H:%M',
        required=False,
    )
    end_time = serializers.TimeField(
        input_formats=['%H:%M', '%H:%M:%S'],
        format='%H:%M',
        required=False,
    )
    interval_seconds = serializers.IntegerField(min_value=10, max_value=3600)
    rotations = MesaCaptureRotationSerializer(many=True, required=False)

    def validate(self, attrs):
        if 'turnos' in attrs:
            if not attrs['turnos']:
                raise serializers.ValidationError({'turnos': 'La ferralla necesita al menos un turno.'})
            nombres = [turno['nombre'].strip().lower() for turno in attrs['turnos']]
            if len(nombres) != len(set(nombres)):
                raise serializers.ValidationError({'turnos': 'Hay dos turnos con el mismo nombre.'})
            return attrs
        horario = attrs.get('horario')
        if horario:
            dias = [item['day'] for item in horario]
            if len(dias) != len(set(dias)):
                raise serializers.ValidationError({'horario': 'Hay dias repetidos.'})
            return attrs
        faltan = [campo for campo in ('active_days', 'start_time', 'end_time') if campo not in attrs]
        if faltan:
            raise serializers.ValidationError({
                'horario': 'Envia horario por dia o active_days, start_time y end_time.',
            })
        if attrs['end_time'] <= attrs['start_time']:
            raise serializers.ValidationError({'end_time': 'La hora de fin tiene que ser posterior a la de inicio.'})
        return attrs

    def validate_active_days(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError('No se pueden repetir dias.')
        return value

    def validate_rotations(self, value):
        mesa_ids = [item['mesa_id'] for item in value]
        if len(mesa_ids) != len(set(mesa_ids)):
            raise serializers.ValidationError('No se puede repetir una mesa.')
        return value


class DeviceCaptureConfigAckSerializer(serializers.Serializer):
    revision = serializers.IntegerField(min_value=1)
    status = serializers.ChoiceField(choices=['applied', 'error'])
    error = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=2000,
    )

    def validate(self, attrs):
        if attrs['status'] == 'error' and not attrs.get('error', '').strip():
            raise serializers.ValidationError(
                {'error': 'Indica el error que impidio aplicar la configuracion.'}
            )
        return attrs

class MesaStateSerializer(serializers.ModelSerializer):
    image_url = serializers.CharField(source='imagen_actual.url', read_only=True)
    # Con pausa, el player tapa la proyeccion con "Mesa en pausa".
    pausa = serializers.SerializerMethodField()

    class Meta:
        model = Mesa
        fields = [
            'id', 'nombre',
            'imagen_actual', 'image_url',
            'mapper_enabled', 'current_image_index', 'calibration_json',
            'blackout', 'locked', 'last_seen', 'check_overlay', 'pausa',
        ]

    def get_pausa(self, obj):
        from api.pausas import pausa_activa
        return pausa_activa(obj)

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # Un player con la version de antes no sabe de pausas: en negro.
        if data['pausa']:
            data['blackout'] = True
        return data
