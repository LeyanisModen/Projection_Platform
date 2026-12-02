"""Estadisticas de un edificio o proyecto: de cada dia solo cuenta la parte
dedicada a lo elegido (sus paneles entre todos los de la ferralla ese dia)."""
from datetime import date, datetime, timedelta

from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import Edificio, EventoFabricacion, Mesa, MesaQueueItem, MesaQueueStatus, Modulo, Proyecto, UserProfile


def aware(*args):
    return timezone.make_aware(datetime(*args))


MANANA = {'nombre': 'Mañana', 'activo': True,
          'horario': {day: ['06:00', '16:00'] for day in ('MON', 'TUE', 'WED', 'THU', 'FRI')}}


class ParteDelDiaTests(APITestCase):
    """Del lunes 28/09 al jueves 01/10/2026, turno de 06:00 a 16:00.

    Lunes: solo el edificio A (dos modulos). Martes: solo el B (dos modulos).
    Miercoles: nada. Jueves: un panel de cada uno, sin terminar ningun modulo.
    Cada dia con trabajo, la fabrica trabaja de 08:00 a 12:00 (4 h).
    """

    def setUp(self):
        self.user = User.objects.create_user('ferralla-parte')
        UserProfile.objects.create(user=self.user, turnos=[MANANA])
        self.client.force_authenticate(self.user)
        self.edificio_a = Edificio.objects.create(nombre='OBRA_A', usuario=self.user)
        self.edificio_b = Edificio.objects.create(nombre='OBRA_B', usuario=self.user)
        self.a = Proyecto.objects.create(nombre='OBRA_A_P1', usuario=self.user, edificio=self.edificio_a,
                                         fecha_montaje=date(2026, 11, 30))
        self.b = Proyecto.objects.create(nombre='OBRA_B_P1', usuario=self.user, edificio=self.edificio_b,
                                         fecha_montaje=date(2026, 11, 30))
        self.inferior = Mesa.objects.create(nombre='Mesa 1', usuario=self.user, tipo='INFERIOR', indice=1)
        self.superior = Mesa.objects.create(nombre='Mesa 3', usuario=self.user, tipo='SUPERIOR', indice=1)
        for proyecto, dia in ((self.a, 28), (self.b, 29)):
            # Dos inferiores de 08:00 a 12:00 y sus superiores de 10:00 a 12:00.
            self._fase(proyecto, 'M1', self.inferior, 'INFERIOR', aware(2026, 9, dia, 8), aware(2026, 9, dia, 10))
            self._fase(proyecto, 'M2', self.inferior, 'INFERIOR', aware(2026, 9, dia, 10), aware(2026, 9, dia, 12))
            self._fase(proyecto, 'M1', self.superior, 'SUPERIOR', aware(2026, 9, dia, 10), aware(2026, 9, dia, 11),
                       termina=True)
            self._fase(proyecto, 'M2', self.superior, 'SUPERIOR', aware(2026, 9, dia, 11), aware(2026, 9, dia, 12),
                       termina=True)
        # Jueves: la mesa 1 hace un panel de cada edificio.
        self._fase(self.a, 'M3', self.inferior, 'INFERIOR', aware(2026, 10, 1, 8), aware(2026, 10, 1, 10))
        self._fase(self.b, 'M3', self.inferior, 'INFERIOR', aware(2026, 10, 1, 10), aware(2026, 10, 1, 12))

    def _fase(self, proyecto, nombre, mesa, fase, desde, hasta, termina=False):
        modulo, _ = Modulo.objects.get_or_create(nombre=nombre, proyecto=proyecto)
        item = MesaQueueItem.objects.create(modulo=modulo, mesa=mesa, fase=fase, status=MesaQueueStatus.HECHO, done_at=hasta)
        momento, indice = desde, 0
        while momento < hasta:
            EventoFabricacion.objects.create(item=item, mesa=mesa, modulo=modulo, fase=fase,
                                             tipo='INICIO' if indice == 0 else 'PASO', paso=indice, at=momento)
            momento += timedelta(minutes=15)
            indice += 1
        EventoFabricacion.objects.create(item=item, mesa=mesa, modulo=modulo, fase=fase, tipo='FIN', at=hasta)
        if termina:
            modulo.estado = 'COMPLETADO'
            modulo.completado_at = hasta
            modulo.save()

    def _stats(self, **params):
        return self.client.get('/api/stats/production/', {'from': '2026-09-28', 'to': '2026-10-01', **params}).data

    def test_sin_eleccion_cuenta_todo_el_dia_como_siempre(self):
        stats = self._stats()
        totales = stats['totals']
        self.assertEqual(totales['modulos_completados'], 4)
        self.assertEqual(totales['horas_productivas'], 40.0)
        self.assertEqual((totales['horas_trabajo'], totales['horas_muertas']), (12.0, 28.0))
        self.assertEqual(totales['modulos_por_hora_trabajo'], round(4 / 12, 2))
        self.assertNotIn('dias_dedicados', totales)
        # El miercoles sale, entero muerto: ahi se ve donde se diluye.
        self.assertEqual([d['fecha'] for d in stats['por_dia']], ['2026-09-28', '2026-09-29', '2026-09-30', '2026-10-01'])

    def test_con_un_edificio_solo_cuentan_sus_horas_y_sus_dias(self):
        stats = self._stats(edificio=self.edificio_a.pk)
        totales = stats['totals']
        self.assertEqual(totales['modulos_completados'], 2)
        # El lunes entero (10 h de turno, 4 de trabajo) y el jueves la mitad (5 y 2).
        self.assertEqual(totales['horas_productivas'], 15.0)
        self.assertEqual((totales['horas_trabajo'], totales['horas_muertas']), (6.0, 9.0))
        self.assertEqual(totales['modulos_por_hora_trabajo'], round(2 / 6, 2))
        self.assertEqual(totales['modulos_por_hora'], round(2 / 15, 2))
        self.assertEqual(totales['dias_dedicados'], 1.5)
        # Ni el martes (del otro edificio) ni el miercoles (sin nada) salen a cero.
        dias = {d['fecha']: d for d in stats['por_dia']}
        self.assertEqual(sorted(dias), ['2026-09-28', '2026-10-01'])
        self.assertEqual((dias['2026-09-28']['horas_trabajo'], dias['2026-09-28']['horas_muertas']), (4.0, 6.0))
        self.assertEqual((dias['2026-10-01']['horas_trabajo'], dias['2026-10-01']['horas_turno']), (2.0, 5.0))
        # Por mesa, la parte de sus paneles: la mesa 1 hizo 3 de 6 y la superior 2 de 4.
        por_mesa = {m['mesa_nombre']: m for m in stats['por_mesa']}
        self.assertEqual(por_mesa['Mesa 1']['horas_trabajo'], 6.0)
        self.assertEqual(por_mesa['Mesa 3']['horas_trabajo'], 2.0)

    def test_con_un_proyecto_tambien(self):
        totales = self._stats(proyecto=self.b.pk)['totals']
        self.assertEqual(totales['modulos_completados'], 2)
        self.assertEqual(totales['horas_trabajo'], 6.0)
        self.assertEqual(totales['dias_dedicados'], 1.5)

    def test_un_dia_de_un_edificio_por_horas_cuenta_su_parte(self):
        por_hora = {
            h['hora']: h for h in self.client.get('/api/stats/production/', {
                'from': '2026-10-01', 'to': '2026-10-01', 'edificio': self.edificio_a.pk,
            }).data['por_hora']
        }
        # A las 09 la fabrica trabajo la hora entera: la mitad es del edificio A.
        self.assertEqual(por_hora['09']['minutos_trabajo'], 30.0)
