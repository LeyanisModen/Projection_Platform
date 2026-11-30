import shutil
import tempfile
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from .etiquetas import codigo_de, datos_etiquetas
from .models import DetalleModuloFase, Edificio, GrupoBastidor, Modulo, Proyecto


def excel(filas, nombre='Resumen kilos.xlsx'):
    from openpyxl import Workbook

    libro = Workbook()
    hoja = libro.active
    hoja.title = 'Resumen'
    for fila in filas:
        hoja.append(fila)
    salida = BytesIO()
    libro.save(salida)
    return SimpleUploadedFile(nombre, salida.getvalue(),
                              content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


class EtiquetasYResumenKilosTests(APITestCase):
    """Dos botones a prueba en la tarjeta del proyecto: las etiquetas de los
    modulos (las nuestras o las que suba Moden) y el Excel del resumen de
    kilos, que se ve como los elementos sueltos."""

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media, MEDIA_REQUIRE_AUTH=True)
        override.enable()
        self.addCleanup(override.disable)
        self.ferralla = User.objects.create_user('sanchos', first_name='Hierros Sanchos')
        self.otra = User.objects.create_user('otra')
        self.admin = User.objects.create_user('oficina', is_staff=True)
        edificio = Edificio.objects.create(nombre='Arkaiate', usuario=self.ferralla)
        self.proyecto = Proyecto.objects.create(
            nombre='ARKAIATE_P03', usuario=self.ferralla, edificio=edificio, planta_tipo='PLANTA', planta_numero=3,
            fecha_montaje=date(2027, 1, 18),
        )
        b1 = GrupoBastidor.objects.create(proyecto=self.proyecto, indice=1)
        b2 = GrupoBastidor.objects.create(proyecto=self.proyecto, indice=2)
        parte = GrupoBastidor.objects.create(proyecto=self.proyecto, indice=2, sufijo='B', dividido_de=b2)
        # Creados desordenados: las etiquetas salen por bastidor y posicion.
        self.m3 = Modulo.objects.create(nombre='M-03', proyecto=self.proyecto, grupo_bastidor=parte, orden_intra=3)
        self.m2 = Modulo.objects.create(nombre='M-02', proyecto=self.proyecto, grupo_bastidor=b2, orden_intra=1)
        self.m1 = Modulo.objects.create(nombre='M-01', proyecto=self.proyecto, grupo_bastidor=b1, orden_intra=1)
        for fase, peso in (('INFERIOR', '700.5'), ('SUPERIOR', '534')):
            DetalleModuloFase.objects.create(modulo=self.m1, fase=fase, peso_malla_final_kg=Decimal(peso))
        self.url = f'/api/proyectos/{self.proyecto.pk}/'

    def test_las_etiquetas_genericas_una_por_modulo_en_orden_de_bastidor(self):
        filas = datos_etiquetas(self.proyecto)
        self.assertEqual([(f['modulo'], f['bastidor'], f['posicion'], f['en_bastidor']) for f in filas], [
            ('M-01', 'Bastidor 1', 1, 1), ('M-02', 'Bastidor 2', 1, 2), ('M-03', 'Bastidor 2', 3, 2),
        ])
        primera = filas[0]
        self.assertEqual(
            (primera['proyecto'], primera['edificio'], primera['planta'], primera['ferralla'],
             primera['peso'], primera['codigo']),
            ('ARKAIATE_P03', 'Arkaiate', 'P3', 'Hierros Sanchos', '1.234,5 kg', codigo_de(self.m1)),
        )
        # La fecha de montaje no va: cambia mucho y la etiqueta pegada no se actualiza.
        self.assertNotIn('montaje', primera)
        self.assertEqual(codigo_de(self.m1), f'MD{self.m1.pk:06d}')
        # Sin los pesos de las dos fases, sin peso.
        self.assertIsNone(filas[1]['peso'])

        self.client.force_authenticate(self.ferralla)
        respuesta = self.client.get(self.url + 'etiquetas/')
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta['Content-Type'], 'application/pdf')
        self.assertIn('Etiquetas_ARKAIATE_P03.pdf', respuesta['Content-Disposition'])
        contenido = respuesta.content
        self.assertTrue(contenido.startswith(b'%PDF'))
        self.assertEqual(contenido.count(b'/Type /Page\n') + contenido.count(b'/Type /Page/'), 3)

    def test_las_que_sube_moden_mandan_y_solo_las_sube_moden(self):
        subidas = SimpleUploadedFile('etiquetas.prn', b'^XA^FDM-01^FS^XZ', content_type='application/octet-stream')
        self.client.force_authenticate(self.ferralla)
        self.assertEqual(self.client.patch(self.url, {'etiquetas_archivo': subidas}, format='multipart').status_code, 403)

        self.client.force_authenticate(self.admin)
        subidas.seek(0)
        respuesta = self.client.patch(self.url, {'etiquetas_archivo': subidas}, format='multipart')
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertTrue(respuesta.data['etiquetas_archivo'].startswith('/media/etiquetas/'))
        self.client.force_authenticate(self.ferralla)
        descarga = self.client.get(self.url + 'etiquetas/')
        self.assertEqual(b''.join(descarga.streaming_content), b'^XA^FDM-01^FS^XZ')
        self.assertIn('etiquetas.prn', descarga['Content-Disposition'])
        # Otra ferralla no las ve.
        self.client.force_authenticate(self.otra)
        self.assertEqual(self.client.get(self.url + 'etiquetas/').status_code, 404)
        # Quitarlas: vuelven las nuestras.
        self.client.force_authenticate(self.admin)
        self.assertIsNone(self.client.patch(self.url, {'etiquetas_archivo': None}, format='json').data['etiquetas_archivo'])
        self.assertEqual(self.client.get(self.url + 'etiquetas/')['Content-Type'], 'application/pdf')

    def test_el_resumen_de_kilos_es_un_excel_que_se_ve_como_los_elementos_sueltos(self):
        self.client.force_authenticate(self.ferralla)
        self.assertEqual(self.client.get(self.url + 'resumen-kilos/').status_code, 404)
        self.assertEqual(
            self.client.patch(self.url, {'resumen_kilos_archivo': excel([['Módulo', 'Kg']])}, format='multipart').status_code,
            403,
        )
        self.client.force_authenticate(self.admin)
        malo = SimpleUploadedFile('resumen.pdf', b'%PDF-1.7', content_type='application/pdf')
        self.assertEqual(self.client.patch(self.url, {'resumen_kilos_archivo': malo}, format='multipart').status_code, 400)
        respuesta = self.client.patch(
            self.url, {'resumen_kilos_archivo': excel([['Módulo', 'Kg'], ['M-01', 1234.5], ['M-02', 980]])},
            format='multipart',
        )
        self.assertEqual(respuesta.status_code, 200, respuesta.data)

        self.client.force_authenticate(self.ferralla)
        datos = self.client.get(self.url + 'resumen-kilos/').data
        self.assertTrue(datos['previsualizable'])
        self.assertTrue(datos['url'].startswith('/media/resumen_kilos/'))
        seccion = datos['hojas'][0]['secciones'][0]
        self.assertEqual((datos['hojas'][0]['nombre'], seccion['columnas'], seccion['filas']),
                         ('Resumen', ['Módulo', 'Kg'], [['M-01', 1234.5], ['M-02', 980]]))
