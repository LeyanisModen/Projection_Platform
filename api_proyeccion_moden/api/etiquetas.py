"""Etiquetas de los modulos de un proyecto, en PDF: una por modulo, para
pegarla en el y que se sepa de que obra, planta, bastidor y modulo es.

Es una etiqueta generica mientras el equipo no diga como la quiere (la
imprimen desde su programa de etiquetas): 100 x 60 mm, una por pagina, en el
orden en que se apilan (bastidor y posicion en el). Si Moden sube un fichero
de etiquetas al proyecto (``Proyecto.etiquetas_archivo``), se descarga ese en
su lugar. El codigo de barras (Code 128) lleva ``MD`` y el id del modulo:
unico y corto, para poder leerlo algun dia desde la aplicacion.
"""
from io import BytesIO

from reportlab.graphics.barcode import code128
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

ANCHO = 100 * mm
ALTO = 60 * mm
MARGEN = 4 * mm
NEGRO = HexColor('#000000')
TINTA = HexColor('#1f2933')
GRIS = HexColor('#7b8794')
LINEA = HexColor('#c9d0d8')
NEGRITA = 'Helvetica-Bold'
NORMAL = 'Helvetica'


def codigo_de(modulo):
    """Lo que lleva el codigo de barras: MD y el id del modulo."""
    return f'MD{modulo.pk:06d}'


def _kg(valor):
    """'1.234,5 kg' (como en el resto de la aplicacion)."""
    if valor is None:
        return None
    texto = f'{float(valor):,.1f}'.replace(',', ' ').replace('.', ',').replace(' ', '.')
    if texto.endswith(',0'):
        texto = texto[:-2]
    return f'{texto} kg'


def _ajustado(texto, fuente, tam, ancho, minimo=7):
    """El tamano de letra mas grande (hasta ``tam``) con el que ``texto`` cabe en ``ancho``."""
    while tam > minimo and stringWidth(texto, fuente, tam) > ancho:
        tam -= 0.5
    return tam


def _recortado(texto, fuente, tam, ancho):
    if stringWidth(texto, fuente, tam) <= ancho:
        return texto
    while texto and stringWidth(texto + '…', fuente, tam) > ancho:
        texto = texto[:-1]
    return texto + '…'


def datos_etiquetas(proyecto):
    """Una fila por modulo, en orden de bastidor y posicion: lo que va en cada etiqueta."""
    from .planning import fecha_de_montaje

    modulos = list(
        proyecto.modulos.select_related('grupo_bastidor__dividido_de').prefetch_related('detalles_fase')
    )
    por_bastidor = {}
    for modulo in modulos:
        grupo = modulo.grupo_bastidor
        raiz = grupo.raiz if grupo else None
        if raiz is not None:
            por_bastidor[raiz.pk] = por_bastidor.get(raiz.pk, 0) + 1

    def orden(modulo):
        grupo = modulo.grupo_bastidor
        indice = grupo.indice if grupo else (modulo.num_bastidor or 10 ** 6)
        return (indice, grupo.sufijo if grupo else '', modulo.orden_intra or 0, modulo.nombre)

    montaje = fecha_de_montaje(proyecto)
    edificio = proyecto.edificio.nombre if proyecto.edificio_id else None
    ferralla = (proyecto.usuario.first_name or proyecto.usuario.username) if proyecto.usuario_id else None
    filas = []
    for modulo in sorted(modulos, key=orden):
        grupo = modulo.grupo_bastidor
        raiz = grupo.raiz if grupo else None
        if raiz is not None:
            bastidor = raiz.etiqueta
            en_bastidor = por_bastidor.get(raiz.pk)
        elif modulo.num_bastidor:
            bastidor, en_bastidor = f'Bastidor {modulo.num_bastidor}', None
        else:
            bastidor, en_bastidor = None, None
        filas.append({
            'proyecto': proyecto.nombre,
            'edificio': edificio,
            'planta': proyecto.planta_etiqueta,
            'ferralla': ferralla,
            'montaje': montaje.strftime('%d/%m/%Y') if montaje else None,
            'modulo': modulo.nombre,
            'bastidor': bastidor,
            'posicion': modulo.orden_intra or None,
            'en_bastidor': en_bastidor,
            'peso': _kg(modulo.peso_total_kg),
            'codigo': codigo_de(modulo),
        })
    return filas


def _dibujar(lienzo, fila):
    ancho_util = ANCHO - 2 * MARGEN
    arriba = ALTO - MARGEN

    # Obra y, a la derecha, la ferralla.
    derecha = fila['ferralla'] or ''
    tam_der = 7
    ancho_der = stringWidth(derecha, NORMAL, tam_der)
    lienzo.setFillColor(TINTA)
    tam = _ajustado(fila['proyecto'], NEGRITA, 11, ancho_util - ancho_der - 3 * mm)
    lienzo.setFont(NEGRITA, tam)
    lienzo.drawString(MARGEN, arriba - 11, _recortado(fila['proyecto'], NEGRITA, tam, ancho_util - ancho_der - 3 * mm))
    if derecha:
        lienzo.setFillColor(GRIS)
        lienzo.setFont(NORMAL, tam_der)
        lienzo.drawRightString(ANCHO - MARGEN, arriba - 10, derecha)

    # Edificio y planta.
    lugar = ' · '.join(p for p in (fila['edificio'], f"Planta {fila['planta']}" if fila['planta'] else None) if p)
    if lugar:
        lienzo.setFillColor(GRIS)
        lienzo.setFont(NORMAL, 8)
        lienzo.drawString(MARGEN, arriba - 21, _recortado(lugar, NORMAL, 8, ancho_util))
    lienzo.setStrokeColor(LINEA)
    lienzo.setLineWidth(0.6)
    lienzo.line(MARGEN, arriba - 25, ANCHO - MARGEN, arriba - 25)

    # El modulo, grande; a la derecha, su bastidor y la posicion en el.
    columna = ANCHO - MARGEN - 30 * mm
    lienzo.setFillColor(TINTA)
    tam = _ajustado(fila['modulo'], NEGRITA, 30, columna - MARGEN - 2 * mm, minimo=10)
    lienzo.setFont(NEGRITA, tam)
    lienzo.drawString(MARGEN, arriba - 27 - tam, _recortado(fila['modulo'], NEGRITA, tam, columna - MARGEN - 2 * mm))
    if fila['bastidor']:
        lienzo.setFont(NEGRITA, 10)
        lienzo.drawRightString(ANCHO - MARGEN, arriba - 40, _recortado(fila['bastidor'], NEGRITA, 10, 30 * mm))
        if fila['posicion']:
            posicion = f"posición {fila['posicion']}" + (f" de {fila['en_bastidor']}" if fila['en_bastidor'] else '')
            lienzo.setFillColor(GRIS)
            lienzo.setFont(NORMAL, 7.5)
            lienzo.drawRightString(ANCHO - MARGEN, arriba - 50, posicion)

    # Codigo de barras (en negro puro, para el lector) con su texto y, a la derecha, el peso.
    barras = code128.Code128(fila['codigo'], barHeight=16 * mm, barWidth=0.38 * mm, humanReadable=False, quiet=False)
    base = MARGEN + 9
    lienzo.setFillColor(NEGRO)
    lienzo.setStrokeColor(NEGRO)
    barras.drawOn(lienzo, MARGEN, base)
    lienzo.setFont(NORMAL, 7)
    lienzo.drawString(MARGEN, base - 8, fila['codigo'])
    lienzo.setFillColor(TINTA)
    if fila['peso']:
        lienzo.setFont(NEGRITA, 13)
        lienzo.drawRightString(ANCHO - MARGEN, base + 22, fila['peso'])
    if fila['montaje']:
        lienzo.setFillColor(GRIS)
        lienzo.setFont(NORMAL, 7)
        lienzo.drawRightString(ANCHO - MARGEN, base + 9, f"Montaje {fila['montaje']}")
    lienzo.setFillColor(GRIS)
    lienzo.setFont(NEGRITA, 7)
    lienzo.drawRightString(ANCHO - MARGEN, MARGEN, 'mod:en')


def pdf_etiquetas(proyecto):
    """Bytes del PDF: una pagina de 100 x 60 mm por modulo (sin modulos, una pagina que lo dice)."""
    salida = BytesIO()
    lienzo = canvas.Canvas(salida, pagesize=(ANCHO, ALTO))
    lienzo.setTitle(f'Etiquetas {proyecto.nombre}')
    lienzo.setAuthor('Moden')
    filas = datos_etiquetas(proyecto)
    for fila in filas:
        _dibujar(lienzo, fila)
        lienzo.showPage()
    if not filas:
        lienzo.setFont(NORMAL, 10)
        lienzo.drawString(MARGEN, ALTO / 2, f'{proyecto.nombre}: sin módulos todavía.')
        lienzo.showPage()
    lienzo.save()
    return salida.getvalue()
