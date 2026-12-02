from datetime import date

from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import Edificio, EventoCalendario, Modulo, PlantaTipo, Proyecto, ProyectoCheckDefinicion

LUNES = date(2026, 9, 14)


def planta(numero, metros=None, dias=5, pastillas=('1',), dias_pastilla=3, ids=None):
    """Una planta del editor: sus pastillas con los dias desde la anterior."""
    ids = ids or [None] * len(pastillas)
    return {
        'tipo': 'PLANTA', 'numero': numero, 'metros': metros, 'dias': dias,
        'pastillas': [{'id': pk, 'nombre': nombre, 'dias': dias_pastilla} for nombre, pk in zip(pastillas, ids)],
    }


class EditorEdificiosTests(APITestCase):
    """El editor de edificios: nombre, inicio y plantas con sus pastillas."""

    def setUp(self):
        self.ferralla = User.objects.create_user('editor-ferralla')
        self.oficina = User.objects.create_user('editor-oficina', is_staff=True)
        self.client.force_authenticate(self.oficina)

    def crear(self, **datos):
        cuerpo = {'nombre': 'ARKAIATE', 'usuario': self.ferralla.pk, 'en_estudio': True, 'fecha_inicio': '2026-09-14',
                  'plantas': [planta(1, 85, 0), planta(2, 170, pastillas=('1', '2')), planta(3, 85)]}
        cuerpo.update(datos)
        return self.client.post('/api/edificios/con-plantas/', cuerpo, format='json')

    def test_crea_un_forjado_por_pastilla_con_su_nombre_fecha_y_modulos(self):
        # El martes 22 es festivo de la ferralla: los dias son laborables suyos.
        EventoCalendario.objects.create(
            titulo='Fiesta', tipo=EventoCalendario.Tipo.FESTIVO, inicio=date(2026, 9, 22), fin=date(2026, 9, 22),
            ferralla=self.ferralla,
        )
        respuesta = self.crear()
        self.assertEqual(respuesta.status_code, 201, respuesta.data)
        forjados = Proyecto.objects.filter(edificio__nombre='ARKAIATE').order_by('fecha_montaje', 'pastilla_orden')
        # Planta 1 el lunes 14; la 2 una semana (5 laborables) despues y su
        # segunda pastilla 3 laborables mas tarde (salta el festivo); la 3, una
        # semana despues de la primera pastilla de la 2.
        self.assertEqual([(p.nombre, p.fecha_montaje, p.modulos_previstos, p.fantasma) for p in forjados], [
            ('ARKAIATE_P1', date(2026, 9, 14), 10, True),
            ('ARKAIATE_P2_1', date(2026, 9, 21), 10, True),
            ('ARKAIATE_P2_2', date(2026, 9, 25), 10, True),
            ('ARKAIATE_P3', date(2026, 9, 29), 10, True),
        ])
        p2 = forjados[1]
        self.assertEqual((p2.planta_tipo, p2.planta_numero, p2.pastilla, p2.pastilla_orden, p2.metros_cuadrados),
                         (PlantaTipo.PLANTA, 2, '1', 1, 85))
        self.assertTrue(all(p.usuario_id == self.ferralla.pk for p in forjados))
        # Lo que devuelve es lo que vuelve a leer el editor: los dias desde la anterior.
        plantas = respuesta.data['plantas']
        self.assertEqual([(p['nombre'], p['dias'], p['metros'], [(x['nombre'], x['dias']) for x in p['pastillas']])
                          for p in plantas], [
            ('Planta 1', 0, 85.0, [('1', 0)]),
            ('Planta 2', 5, 170.0, [('1', 0), ('2', 3)]),
            ('Planta 3', 5, 85.0, [('1', 0)]),
        ])
        self.assertEqual(respuesta.data['fecha_inicio'], '2026-09-14')
        self.assertTrue(respuesta.data['en_estudio'])

    def test_mover_el_inicio_mueve_todo_y_renombrar_cambia_lo_que_esta_en_estudio(self):
        datos = self.crear().data
        url = f"/api/edificios/{datos['id']}/plantas/"
        datos.update({'nombre': 'ARKAIATE2', 'fecha_inicio': '2026-09-21'})
        respuesta = self.client.put(url, datos, format='json')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(
            list(Proyecto.objects.filter(edificio_id=datos['id']).order_by('fecha_montaje', 'pastilla_orden')
                 .values_list('nombre', 'fecha_montaje')),
            [('ARKAIATE2_P1', date(2026, 9, 21)), ('ARKAIATE2_P2_1', date(2026, 9, 28)),
             ('ARKAIATE2_P2_2', date(2026, 10, 1)), ('ARKAIATE2_P3', date(2026, 10, 5))],
        )
        # Bajar la planta 2 a una pastilla: la segunda (en estudio) se quita y la primera se llama P2.
        datos = respuesta.data
        datos['plantas'][1]['pastillas'] = datos['plantas'][1]['pastillas'][:1]
        respuesta = self.client.put(url, datos, format='json')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(sorted(Proyecto.objects.filter(edificio_id=datos['id']).values_list('nombre', flat=True)),
                         ['ARKAIATE2_P1', 'ARKAIATE2_P2', 'ARKAIATE2_P3'])

    def test_lo_que_ya_esta_en_la_ferralla_no_se_renombra_ni_se_quita(self):
        datos = self.crear().data
        url = f"/api/edificios/{datos['id']}/plantas/"
        real = Proyecto.objects.get(nombre='ARKAIATE_P1')
        Proyecto.objects.filter(pk=real.pk).update(fantasma=False, aceptado_por_ferralla_at=timezone.now(), modulos_previstos=40)
        datos['nombre'] = 'OTRO'
        respuesta = self.client.put(url, datos, format='json')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        real.refresh_from_db()
        self.assertEqual((real.nombre, real.modulos_previstos), ('ARKAIATE_P1', 40))
        self.assertFalse(respuesta.data['en_estudio'])
        # Quitar la planta 1 (en la ferralla) no se deja.
        datos = respuesta.data
        datos['plantas'] = datos['plantas'][1:]
        respuesta = self.client.put(url, datos, format='json')
        self.assertEqual(respuesta.status_code, 400)
        self.assertIn('ARKAIATE_P1', respuesta.data['detail'])
        self.assertTrue(Proyecto.objects.filter(pk=real.pk).exists())

    def test_nuevo_sin_estudio_queda_pendiente_de_aceptar_y_se_comprueba_lo_que_llega(self):
        ProyectoCheckDefinicion.objects.create(titulo='Planos', dias_antes_montaje=10)
        respuesta = self.crear(en_estudio=False, plantas=[planta(1, 85, 0)])
        self.assertEqual(respuesta.status_code, 201, respuesta.data)
        proyecto = Proyecto.objects.get(nombre='ARKAIATE_P1')
        self.assertFalse(proyecto.fantasma)
        self.assertIsNone(proyecto.aceptado_por_ferralla_at)
        # Como cualquier proyecto nuevo, con su lista de control.
        self.assertTrue(proyecto.checks.exists())
        for malo in (
            {'nombre': 'CON ESPACIO'},
            {'nombre': 'ARKAIATE'},  # ya existe en esa ferralla
            {'nombre': 'B', 'fecha_inicio': None},
            {'nombre': 'C', 'plantas': [planta(1, pastillas=('1', '1'))]},
            {'nombre': 'D', 'plantas': [planta(1), planta(1)]},
            {'nombre': 'E', 'usuario': self.oficina.pk},
        ):
            self.assertEqual(self.crear(**malo).status_code, 400, malo)
        self.client.force_authenticate(self.ferralla)
        self.assertEqual(self.crear(nombre='F').status_code, 403)

    def test_borrar_un_edificio_entero_solo_si_todo_esta_en_estudio(self):
        datos = self.crear().data
        url = f"/api/edificios/{datos['id']}/"
        forjado = Proyecto.objects.filter(edificio_id=datos['id']).first()
        Proyecto.objects.filter(pk=forjado.pk).update(fantasma=False)
        respuesta = self.client.delete(url)
        self.assertEqual(respuesta.status_code, 400)
        self.assertEqual(Proyecto.objects.filter(edificio_id=datos['id']).count(), 4)
        Proyecto.objects.filter(pk=forjado.pk).update(fantasma=True)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(Edificio.objects.filter(pk=datos['id']).exists())
        self.assertFalse(Proyecto.objects.filter(nombre__startswith='ARKAIATE').exists())

    def test_sotanos_cubierta_y_caseton_con_su_codigo_punto_en_el_nombre_y_modulos_por_pastilla(self):
        plantas = [
            {'tipo': 'SOTANO', 'numero': 1, 'dias': 0, 'pastillas': [{'nombre': '1', 'modulos': 30}]},
            {'tipo': 'PLANTA', 'numero': 2, 'dias': 5, 'pastillas': [
                {'nombre': 'A', 'modulos': 12}, {'nombre': 'B.2', 'modulos': 20, 'dias': 3},
            ]},
            {'tipo': 'CUBIERTA', 'numero': None, 'dias': 5, 'pastillas': [{'nombre': '1', 'modulos': 8}]},
            {'tipo': 'CASETON', 'numero': None, 'codigo': 'CASETON', 'dias': 5, 'pastillas': [{'nombre': '1', 'modulos': 2}]},
        ]
        respuesta = self.crear(nombre='ZorrozaurreRZ6.1', medida='modulos', plantas=plantas)
        self.assertEqual(respuesta.status_code, 201, respuesta.data)
        self.assertEqual(
            list(Proyecto.objects.filter(edificio_id=respuesta.data['id']).order_by('fecha_montaje', 'pastilla_orden')
                 .values_list('nombre', 'planta_tipo', 'planta_numero', 'modulos_previstos')),
            [('ZorrozaurreRZ6.1_PS1', 'SOTANO', 1, 30), ('ZorrozaurreRZ6.1_P2_A', 'PLANTA', 2, 12),
             ('ZorrozaurreRZ6.1_P2_B.2', 'PLANTA', 2, 20), ('ZorrozaurreRZ6.1_CUB', 'CUBIERTA', None, 8),
             ('ZorrozaurreRZ6.1_CASETON', 'CASETON', None, 2)],
        )
        # Se vuelve a leer igual: tipo, codigo y modulos de cada pastilla.
        datos = respuesta.data
        self.assertEqual(datos['medida'], 'modulos')
        self.assertEqual([(p['tipo'], p['numero'], p['codigo'], [x['modulos'] for x in p['pastillas']]) for p in datos['plantas']], [
            ('SOTANO', 1, 'PS1', [30]), ('PLANTA', 2, 'P2', [12, 20]), ('CUBIERTA', None, 'CUB', [8]),
            ('CASETON', None, 'CASETON', [2]),
        ])
        # Por superficie, cada pastilla con la suya.
        datos['medida'] = 'metros'
        datos['plantas'][1]['pastillas'][0]['metros'] = 85
        datos['plantas'][1]['pastillas'][1]['metros'] = 170
        respuesta = self.client.put(f"/api/edificios/{datos['id']}/plantas/", datos, format='json')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(sorted(Proyecto.objects.filter(nombre__startswith='ZorrozaurreRZ6.1_P2').values_list('nombre', 'modulos_previstos')),
                         [('ZorrozaurreRZ6.1_P2_A', 10), ('ZorrozaurreRZ6.1_P2_B.2', 20)])
        for malo in (
            [{'tipo': 'PLANTA', 'numero': None, 'pastillas': [{'nombre': '1'}]}],
            [{'tipo': 'PLANTA', 'numero': 1, 'pastillas': [{'nombre': '1'}]},
             {'tipo': 'CUBIERTA', 'codigo': 'p1', 'dias': 5, 'pastillas': [{'nombre': '1'}]}],
            [{'tipo': 'PLANTA', 'numero': 1, 'codigo': 'CON ESPACIO', 'pastillas': [{'nombre': '1'}]}],
        ):
            self.assertEqual(self.crear(nombre='OTRO', plantas=malo).status_code, 400, malo)

    def test_un_edificio_hecho_por_nombres_se_lee_con_sus_plantas(self):
        edificio = Edificio.objects.create(nombre='ESNABIDE_27', usuario=self.ferralla)
        for tipo, numero, montaje in ((PlantaTipo.BAJA, None, date(2026, 9, 14)), (PlantaTipo.PLANTA, 1, date(2026, 9, 21))):
            proyecto = Proyecto.objects.create(
                nombre=f'ESNABIDE_27_{"PB" if numero is None else "P1"}', usuario=self.ferralla, edificio=edificio,
                planta_tipo=tipo, planta_numero=numero, fecha_montaje=montaje,
            )
            Modulo.objects.create(nombre='M1', proyecto=proyecto)
        datos = self.client.get(f'/api/edificios/{edificio.pk}/plantas/').data
        self.assertEqual([(p['nombre'], p['etiqueta'], p['dias'], p['pastillas'][0]['modulos']) for p in datos['plantas']],
                         [('Planta baja', 'PB', 0, 1), ('Planta 1', 'P1', 5, 1)])
        self.assertFalse(datos['en_estudio'])


class OjoPlanificacionTests(APITestCase):
    """Un proyecto en estudio se aparta de la planificacion sin borrarlo."""

    def test_lo_apartado_sale_en_la_lista_pero_no_cuenta(self):
        from .planificacion_moden import planificacion_ferralla

        ferralla = User.objects.create_user('ojo-ferralla')
        oficina = User.objects.create_user('ojo-oficina', is_staff=True)
        real = Proyecto.objects.create(nombre='Real', usuario=ferralla, fecha_montaje=date(2026, 9, 21),
                                       aceptado_por_ferralla_at=timezone.now())
        Modulo.objects.bulk_create([Modulo(nombre=f'M{i}', proyecto=real) for i in range(10)])
        estudio = Proyecto.objects.create(nombre='Estudio', usuario=ferralla, fecha_montaje=date(2026, 9, 21),
                                          fantasma=True, modulos_previstos=10)
        antes = planificacion_ferralla(ferralla, LUNES, date(2026, 10, 30))
        self.assertEqual(antes['dias'][0]['con_fantasmas'], 4.0)

        self.client.force_authenticate(ferralla)
        self.assertEqual(self.client.patch(f'/api/proyectos/{estudio.pk}/', {'oculto_planificacion': True},
                                           format='json').status_code, 404)
        self.client.force_authenticate(oficina)
        respuesta = self.client.patch(f'/api/proyectos/{estudio.pk}/', {'oculto_planificacion': True}, format='json')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)

        datos = planificacion_ferralla(ferralla, LUNES, date(2026, 10, 30))
        self.assertEqual(datos['dias'][0]['con_fantasmas'], 2.0)
        self.assertEqual((datos['resumen']['fantasmas'], datos['resumen']['ocultos'], datos['resumen']['modulos_fantasmas']),
                         (0, 1, 0))
        fila = next(f for f in datos['proyectos'] if f['id'] == estudio.pk)
        self.assertTrue(fila['oculto'])
        self.assertEqual(fila['modulos_pendientes'], 10)
        self.assertNotIn(estudio.pk, [e['proyecto'] for e in datos['entregas']])

    def test_el_ojo_del_edificio_aparta_todo_lo_que_tiene_en_estudio(self):
        from .planificacion_moden import planificacion_ferralla

        ferralla = User.objects.create_user('ojo-edificio-ferralla')
        oficina = User.objects.create_user('ojo-edificio-oficina', is_staff=True)
        edificio = Edificio.objects.create(nombre='TORRE', usuario=ferralla)
        real = Proyecto.objects.create(nombre='TORRE_P1', usuario=ferralla, edificio=edificio, fecha_montaje=date(2026, 9, 21),
                                       aceptado_por_ferralla_at=timezone.now())
        Modulo.objects.bulk_create([Modulo(nombre=f'M{i}', proyecto=real) for i in range(10)])
        for numero in (2, 3):
            Proyecto.objects.create(nombre=f'TORRE_P{numero}', usuario=ferralla, edificio=edificio, fantasma=True,
                                    fecha_montaje=date(2026, 9, 28), modulos_previstos=10)
        url = f'/api/edificios/{edificio.pk}/planificacion/'
        self.client.force_authenticate(ferralla)
        self.assertEqual(self.client.post(url, {'oculto': True}, format='json').status_code, 403)
        self.client.force_authenticate(oficina)
        self.assertEqual(self.client.post(url, {'oculto': 'si'}, format='json').status_code, 400)
        respuesta = self.client.post(url, {'oculto': True}, format='json')
        self.assertEqual(respuesta.data, {'oculto': True, 'forjados': 2})
        # Lo real sigue contando; lo en estudio, apartado entero.
        self.assertEqual(
            sorted(Proyecto.objects.filter(edificio=edificio).values_list('nombre', 'oculto_planificacion')),
            [('TORRE_P1', False), ('TORRE_P2', True), ('TORRE_P3', True)],
        )
        datos = planificacion_ferralla(ferralla, LUNES, date(2026, 10, 30))
        self.assertEqual((datos['resumen']['fantasmas'], datos['resumen']['ocultos']), (0, 2))
        self.client.post(url, {'oculto': False}, format='json')
        self.assertFalse(Proyecto.objects.filter(edificio=edificio, oculto_planificacion=True).exists())
