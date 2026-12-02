import { ChangeDetectionStrategy, ChangeDetectorRef, Component, OnInit, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { ApiService, EdificioPlantas, PlantaEdificio } from '../services/api.service';

// Superficie media de un modulo, como en el servidor (api/edificios.py).
export const METROS_POR_MODULO = 8.5;
// Una planta por semana y las pastillas de una planta cada 3 dias (laborables).
export const DIAS_ENTRE_PLANTAS = 5;
export const DIAS_ENTRE_PASTILLAS = 3;
const DIAS_SEMANA = ['dom', 'lun', 'mar', 'mié', 'jue', 'vie', 'sáb'];
// Nombres de edificio, codigos y pastillas: letras, numeros, _, - y . (sin espacios).
const NOMBRE_VALIDO = /^[\p{L}\p{N}_.-]+$/u;

export type Medida = 'metros' | 'modulos';

/** Una pastilla en el editor: lo que se guarda y lo que ya se sabe de su forjado. */
export interface FilaPastilla {
  id: number | null;
  nombre: string;
  dias: number;
  metros: number | null;
  modulos: number | null;
  /** El forjado ya esta en la ferralla: su nombre y sus modulos no cambian desde aqui. */
  real: boolean;
  proyecto: string | null;
  fechaFerralla: string | null;
}

export interface FilaPlanta {
  tipo: string;
  numero: number | null;
  /** Lo que pone la planta en el nombre de sus proyectos (EDIFICIO_<codigo>). */
  codigo: string;
  /** Puesto a mano: ya no sigue al tipo y el numero. */
  codigoEditado: boolean;
  dias: number;
  pastillas: FilaPastilla[];
}

function iso(dia: Date): string {
  return `${dia.getFullYear()}-${String(dia.getMonth() + 1).padStart(2, '0')}-${String(dia.getDate()).padStart(2, '0')}`;
}

/** El dia que cae ``dias`` laborables (lunes a viernes sin festivos) despues de ``desde``. */
export function sumarLaborables(desde: string, dias: number, festivos: Set<string>): string {
  const [y, m, d] = desde.split('-').map(Number);
  const dia = new Date(y, m - 1, d);
  for (let n = 0; n < dias; n++) {
    do {
      dia.setDate(dia.getDate() + 1);
    } while (dia.getDay() === 0 || dia.getDay() === 6 || festivos.has(iso(dia)));
  }
  return iso(dia);
}

/** "lun 21/09". */
export function diaCorto(fecha: string | null): string {
  if (!fecha) return '—';
  const [y, m, d] = fecha.split('-').map(Number);
  return `${DIAS_SEMANA[new Date(y, m - 1, d).getDay()]} ${String(d).padStart(2, '0')}/${String(m).padStart(2, '0')}`;
}

/** Modulos de una superficie, a la media de un modulo. */
export function modulosDe(metros: number | null): number | null {
  return metros ? Math.max(1, Math.round(metros / METROS_POR_MODULO)) : null;
}

/** Lo que pone la planta en el nombre de sus proyectos, como en la oficina (_P3, _PB, _PS1, _CUB, _CAS...). */
export function codigoPorDefecto(tipo: string, numero: number | null): string {
  const n = numero ?? '';
  switch (tipo) {
    case 'SOTANO': return `PS${n}`;
    case 'SEMISOTANO': return 'PSS';
    case 'BAJA': return 'PB';
    case 'ENTREPLANTA': return `PM${n}`;
    case 'PLANTA': return `P${n}`;
    case 'CUBIERTA': return `CUB${n}`;
    case 'CASETON': return `CAS${n}`;
    default: return 'P';
  }
}

/** Sotano -2, Planta baja, Planta 3, Cubierta, Casetón. */
export function nombrePlanta(tipo: string, numero: number | null): string {
  const n = numero === null ? '' : ` ${numero}`;
  switch (tipo) {
    case 'SOTANO': return `Sótano -${numero ?? 1}`;
    case 'SEMISOTANO': return 'Semisótano';
    case 'BAJA': return 'Planta baja';
    case 'ENTREPLANTA': return `Entreplanta${n}`;
    case 'PLANTA': return `Planta${n}`;
    case 'CUBIERTA': return `Cubierta${n}`;
    case 'CASETON': return `Casetón${n}`;
    default: return 'Sin planta';
  }
}

/** De abajo arriba: sotanos (el mas hondo primero), semisotano, baja, entreplanta, plantas, cubierta y caseton. */
export function ordenPlanta(tipo: string, numero: number | null): number {
  const grupo = ['SOTANO', 'SEMISOTANO', 'BAJA', 'ENTREPLANTA', 'PLANTA', 'CUBIERTA', 'CASETON'].indexOf(tipo);
  const n = numero ?? 0;
  return (grupo < 0 ? 9 : grupo) * 1000 + (tipo === 'SOTANO' ? 500 - n : n);
}

/** Lo que cambia en una planta lo heredan las siguientes que tenian lo mismo
 *  (crece con el edificio): de la planta ``desde`` en adelante, mientras
 *  ``valor`` de la siguiente sea ``antes``, se le pone ``despues``. */
export function heredar<T>(plantas: FilaPlanta[], desde: number, valor: (p: FilaPlanta) => T | undefined,
                           poner: (p: FilaPlanta) => void, antes: T): void {
  for (let i = desde + 1; i < plantas.length; i++) {
    if (valor(plantas[i]) !== antes) break;
    poner(plantas[i]);
  }
}

/** Una pastilla nueva, sin forjado. */
function pastillaNueva(nombre: string, dias: number, metros: number | null = null, modulos: number | null = null): FilaPastilla {
  return { id: null, nombre, dias, metros, modulos, real: false, proyecto: null, fechaFerralla: null };
}

/**
 * Editor de edificios: nombre, ferralla, inicio, cuantos sotanos y cuantas
 * plantas. La lista va siempre de abajo arriba (sotanos -2, -1, planta baja,
 * plantas, cubierta y caseton) y cualquier planta se puede quitar (un edificio
 * que empieza en la planta 2). Cada planta con sus pastillas (cada pastilla es
 * un forjado), y cada pastilla con sus metros cuadrados o sus modulos. Las
 * fechas van como dias laborables entre una y otra sumados al inicio: al mover
 * el inicio se mueve todo. Lo que se cambia en una planta lo heredan las de
 * encima que tenian lo mismo. Sirve para lo que esta en estudio y para
 * proyectos de verdad; se borra entero solo si todo esta en estudio.
 */
@Component({
  selector: 'app-editor-edificio',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormsModule],
  styleUrls: ['../admin/admin-theme.css', './editor-edificio.component.css'],
  template: `
<div class="modal-backdrop" (click)="cancelar()"></div>
<div class="custom-modal">
  <form class="modal-content ee-dialogo" role="dialog" aria-modal="true" aria-labelledby="ee-titulo" (ngSubmit)="guardar()" autocomplete="off">
    <div class="modal-header">
      <h5 id="ee-titulo">{{ edificioId() ? 'Edificio' : 'Nuevo edificio' }}</h5>
      <button type="button" class="close" (click)="cancelar()" aria-label="Cerrar"><span>&times;</span></button>
    </div>
    <div class="modal-body ee-cuerpo">
      @if (cargando()) {
        <p class="meta">Cargando el edificio…</p>
      } @else {
      <div class="ee-datos">
        <label>Nombre
          <input type="text" class="field" name="nombre" [(ngModel)]="nombre" maxlength="200" required [disabled]="ocupado()">
        </label>
        @if (!edificioId()) {
        <label>Ferralla
          <select class="field" name="ferralla" [ngModel]="usuario" (ngModelChange)="elegirFerralla($event)" required [disabled]="ocupado()">
            @for (opcion of ferrallas(); track opcion.id) { <option [ngValue]="opcion.id">{{ opcion.nombre }}</option> }
          </select>
        </label>
        }
        <label>Inicio
          <input type="date" class="field" name="inicio" [(ngModel)]="fechaInicio" required [disabled]="ocupado()">
        </label>
        <label>Sótanos
          <input type="number" class="field ee-corto" name="sotanos" min="0" max="20" step="1" [ngModel]="cuantos('SOTANO')"
            (ngModelChange)="cambiarSotanos($event)" [disabled]="ocupado()">
        </label>
        <label>Plantas
          <input type="number" class="field ee-corto" name="cuantas" min="0" max="150" step="1" [ngModel]="cuantos('PLANTA')"
            (ngModelChange)="cambiarPlantas($event)" [disabled]="ocupado()">
        </label>
        <label>Parcela (bastidores)
          <input type="number" class="field ee-corto" name="parcela" min="0" step="1" [(ngModel)]="parcela" placeholder="—" [disabled]="ocupado()">
        </label>
        <span class="ee-medida" role="radiogroup" aria-label="Cómo se da cada forjado">
          <label class="ee-check"><input type="radio" name="medida" value="metros" [(ngModel)]="medida" [disabled]="ocupado()"> m²</label>
          <label class="ee-check"><input type="radio" name="medida" value="modulos" [(ngModel)]="medida" [disabled]="ocupado()"> Módulos</label>
        </span>
        @if (!edificioId()) {
        <label class="ee-check"><input type="checkbox" name="estudio" [(ngModel)]="enEstudio" [disabled]="ocupado()"> En estudio</label>
        }
      </div>

      @if (plantas.length) {
      <div class="ee-tabla" role="table" aria-label="Plantas del edificio">
        <div class="ee-fila ee-cabecera" role="row">
          <span role="columnheader">Planta</span><span role="columnheader">Nombre</span><span role="columnheader">Pastillas</span>
          <span role="columnheader">{{ medida === 'metros' ? 'm²' : 'Módulos' }}</span><span role="columnheader">Días</span>
          <span role="columnheader">Montaje</span><span role="columnheader" class="ee-num">{{ medida === 'metros' ? 'Módulos' : '' }}</span>
          <span role="columnheader">Proyecto</span><span role="columnheader"></span>
        </div>
        @for (planta of plantas; track $index; let i = $index) {
        <div class="ee-fila ee-planta" role="row">
          <span class="ee-nombre" role="cell">{{ nombrePlanta(planta.tipo, planta.numero) }}</span>
          <span role="cell"><input type="text" class="field" maxlength="30" [name]="'c' + i" [ngModel]="planta.codigo"
            (ngModelChange)="cambiarCodigo(i, $event)" [disabled]="ocupado()" [attr.aria-label]="'Nombre en el proyecto de ' + nombrePlanta(planta.tipo, planta.numero)"></span>
          <span role="cell"><input type="number" class="field" min="1" max="20" step="1" [name]="'p' + i" [ngModel]="planta.pastillas.length"
            (ngModelChange)="cambiarPastillas(i, $event)" [disabled]="ocupado()" [attr.aria-label]="'Pastillas de ' + nombrePlanta(planta.tipo, planta.numero)"></span>
          @if (planta.pastillas.length === 1) {
            <span role="cell"><input type="number" class="field" min="0" step="1" [name]="'m' + i + '-0'" [ngModel]="cantidad(i, 0)"
              (ngModelChange)="cambiarCantidad(i, 0, $event)" [disabled]="ocupado() || bloqueada(i, 0)"
              [attr.aria-label]="(medida === 'metros' ? 'Metros cuadrados de ' : 'Módulos de ') + nombrePlanta(planta.tipo, planta.numero)"></span>
          } @else {
            <span role="cell" class="ee-num ee-suma">{{ sumaPlanta(i) ?? '' }}</span>
          }
          <span role="cell">
            @if (i) {
            <input type="number" class="field" min="0" max="250" step="1" [name]="'d' + i" [(ngModel)]="planta.dias"
              [disabled]="ocupado()" [attr.aria-label]="'Días laborables desde la planta anterior: ' + nombrePlanta(planta.tipo, planta.numero)">
            } @else { <span class="meta">—</span> }
          </span>
          @if (planta.pastillas.length === 1) {
            <span role="cell">{{ diaCorto(fecha(i, 0)) }}@if (planta.pastillas[0].fechaFerralla; as suya) {<span class="meta"> · ferralla {{ diaCorto(suya) }}</span>}</span>
            <span role="cell" class="ee-num">{{ medida === 'metros' ? (modulos(i, 0) ?? '—') : '' }}</span>
            <span role="cell" class="ee-proyecto" [class.ee-estudio]="!planta.pastillas[0].real">{{ proyecto(i, 0) }}</span>
          } @else {
            <span role="cell"></span>
            <span role="cell" class="ee-num">{{ medida === 'metros' ? (modulosPlanta(i) ?? '—') : '' }}</span>
            <span role="cell"></span>
          }
          <span role="cell">
            @if (!tieneReal(i)) {
            <button type="button" class="btn-icon danger ee-quitar" (click)="quitar(i)" [disabled]="ocupado()"
              title="Quitar esta planta" [attr.aria-label]="'Quitar ' + nombrePlanta(planta.tipo, planta.numero)">
              <i class="fa fa-trash-o" aria-hidden="true"></i>
            </button>
            }
          </span>
        </div>
        @if (planta.pastillas.length > 1) {
          @for (pastilla of planta.pastillas; track $index; let j = $index) {
          <div class="ee-fila ee-pastilla" role="row">
            <span role="cell" class="ee-sangria">Pastilla</span>
            <span role="cell"><input type="text" class="field" maxlength="20" [name]="'n' + i + '-' + j" [ngModel]="pastilla.nombre"
              (ngModelChange)="cambiarNombre(i, j, $event)" [disabled]="ocupado()" [attr.aria-label]="'Nombre de la pastilla ' + (j + 1) + ' de ' + nombrePlanta(planta.tipo, planta.numero)"></span>
            <span role="cell"></span>
            <span role="cell"><input type="number" class="field" min="0" step="1" [name]="'m' + i + '-' + j" [ngModel]="cantidad(i, j)"
              (ngModelChange)="cambiarCantidad(i, j, $event)" [disabled]="ocupado() || bloqueada(i, j)"
              [attr.aria-label]="(medida === 'metros' ? 'Metros cuadrados de ' : 'Módulos de ') + nombrePlanta(planta.tipo, planta.numero) + ', pastilla ' + pastilla.nombre"></span>
            <span role="cell">
              @if (j) {
              <input type="number" class="field" min="0" max="250" step="1" [name]="'dp' + i + '-' + j" [ngModel]="pastilla.dias"
                (ngModelChange)="cambiarDiasPastilla(i, j, $event)" [disabled]="ocupado()"
                [attr.aria-label]="'Días laborables desde la pastilla anterior: ' + nombrePlanta(planta.tipo, planta.numero) + ', pastilla ' + pastilla.nombre">
              } @else { <span class="meta">—</span> }
            </span>
            <span role="cell">{{ diaCorto(fecha(i, j)) }}@if (pastilla.fechaFerralla; as suya) {<span class="meta"> · ferralla {{ diaCorto(suya) }}</span>}</span>
            <span role="cell" class="ee-num">{{ medida === 'metros' ? (modulos(i, j) ?? '—') : '' }}</span>
            <span role="cell" class="ee-proyecto" [class.ee-estudio]="!pastilla.real">{{ proyecto(i, j) }}</span>
            <span role="cell"></span>
          </div>
          }
        }
        }
      </div>
      }
      @if (plantas.length && faltan().length) {
      <div class="ee-anadir">
        @for (tipo of faltan(); track tipo) {
        <button type="button" class="btn btn-sm" (click)="anadir(tipo)" [disabled]="ocupado()">
          <i class="fa fa-plus" aria-hidden="true"></i> {{ nombrePlanta(tipo, null) }}
        </button>
        }
      </div>
      }
      }
      @if (error()) { <p class="alert-inline" role="alert">{{ error() }}</p> }
    </div>
    <div class="modal-footer">
      @if (edificioId() && borrable) {
        <button type="button" class="btn btn-danger ee-borrar" (click)="borrar()" [disabled]="ocupado()">Borrar edificio</button>
      }
      <button type="button" class="btn" (click)="cancelar()" [disabled]="guardando()">Cancelar</button>
      <button type="submit" class="btn btn-primary" [disabled]="ocupado() || !valido">{{ guardando() ? 'Guardando…' : 'Guardar' }}</button>
    </div>
  </form>
</div>
`,
})
export class EditorEdificioComponent implements OnInit {
  private readonly api = inject(ApiService);
  private readonly cd = inject(ChangeDetectorRef);

  /** El edificio que se edita; null: uno nuevo. */
  readonly edificioId = input<number | null>(null);
  /** Para uno nuevo: las ferrallas para elegir y la que sale elegida. */
  readonly ferrallas = input<Array<{ id: number; nombre: string }>>([]);
  readonly ferralla = input<number | null>(null);
  /** Se cierra; true si ha cambiado algo (guardado o borrado). */
  readonly cerrado = output<boolean>();

  readonly cargando = signal(false);
  readonly guardando = signal(false);
  readonly error = signal('');
  readonly diaCorto = diaCorto;
  readonly nombrePlanta = nombrePlanta;

  nombre = '';
  usuario: number | null = null;
  fechaInicio = '';
  parcela: number | null = null;
  enEstudio = true;
  borrable = true;
  medida: Medida = 'metros';
  plantas: FilaPlanta[] = [];
  private festivos = new Set<string>();

  ngOnInit(): void {
    const id = this.edificioId();
    if (id === null) {
      this.usuario = this.ferralla() ?? this.ferrallas()[0]?.id ?? null;
      this.cargarFestivos();
      return;
    }
    this.cargando.set(true);
    this.api.getEdificioPlantas(id).subscribe({
      next: datos => {
        this.leer(datos);
        this.cargando.set(false);
        this.cargarFestivos();
      },
      error: () => {
        this.error.set('No se pudo cargar el edificio.');
        this.cargando.set(false);
      },
    });
  }

  ocupado(): boolean {
    return this.cargando() || this.guardando();
  }

  private leer(datos: EdificioPlantas): void {
    this.nombre = datos.nombre;
    this.usuario = datos.usuario;
    this.fechaInicio = datos.fecha_inicio ?? '';
    this.parcela = datos.parcela_bastidores;
    this.enEstudio = datos.en_estudio;
    this.borrable = datos.en_estudio;
    this.medida = datos.medida ?? 'metros';
    this.plantas = datos.plantas.map(p => {
      const tipo = p.tipo ?? 'PLANTA';
      const porDefecto = codigoPorDefecto(tipo, p.numero);
      return {
        tipo,
        numero: p.numero,
        codigo: p.codigo ?? porDefecto,
        codigoEditado: (p.codigo ?? porDefecto) !== porDefecto,
        dias: p.dias,
        pastillas: p.pastillas.map(x => ({
          id: x.id, nombre: x.nombre, dias: x.dias, metros: x.metros ?? null, modulos: x.modulos ?? null,
          real: x.en_estudio === false, proyecto: x.proyecto ?? null, fechaFerralla: x.fecha_ferralla ?? null,
        })),
      };
    });
  }

  private cargarFestivos(): void {
    if (this.usuario === null) return;
    const usuario = this.usuario;
    this.api.getFestivosFerralla(usuario).subscribe({
      next: dias => {
        if (this.usuario !== usuario) return;
        this.festivos = new Set(dias);
        this.cd.markForCheck();
      },
      error: () => undefined,
    });
  }

  elegirFerralla(id: number): void {
    this.usuario = id;
    this.cargarFestivos();
  }

  cuantos(tipo: string): number {
    return this.plantas.filter(p => p.tipo === tipo).length;
  }

  /** Lo que falta de lo de siempre (cubierta, caseton y, con sotanos, la baja), para volver a ponerlo. */
  faltan(): string[] {
    const tipos = this.cuantos('SOTANO') ? ['BAJA', 'CUBIERTA', 'CASETON'] : ['CUBIERTA', 'CASETON'];
    return tipos.filter(tipo => !this.plantas.some(p => p.tipo === tipo));
  }

  /** Una planta nueva como la de su mismo tipo mas cercana (o la de abajo): pastillas, nombres, dias y cantidades. */
  private nueva(tipo: string, numero: number | null): FilaPlanta {
    const orden = ordenPlanta(tipo, numero);
    const abajo = [...this.plantas].reverse().find(p => ordenPlanta(p.tipo, p.numero) < orden);
    const igual = this.plantas.filter(p => p.tipo === tipo)
      .sort((a, b) => Math.abs(ordenPlanta(a.tipo, a.numero) - orden) - Math.abs(ordenPlanta(b.tipo, b.numero) - orden))[0];
    const modelo = abajo ?? this.plantas[0];
    return {
      tipo, numero, codigo: codigoPorDefecto(tipo, numero), codigoEditado: false, dias: DIAS_ENTRE_PLANTAS,
      pastillas: (modelo?.pastillas ?? [pastillaNueva('1', 0)]).map((x, j) => pastillaNueva(
        x.nombre, j ? x.dias : 0, igual?.pastillas[j]?.metros ?? null, igual?.pastillas[j]?.modulos ?? null,
      )),
    };
  }

  /** De abajo arriba; la primera, sin dias desde la anterior. */
  private ordenar(plantas: FilaPlanta[]): void {
    plantas.sort((a, b) => ordenPlanta(a.tipo, a.numero) - ordenPlanta(b.tipo, b.numero));
    if (plantas.length) plantas[0].dias = 0;
    for (let i = 1; i < plantas.length; i++) {
      if (!plantas[i].dias && plantas[i].pastillas.every(x => x.id === null)) plantas[i].dias = DIAS_ENTRE_PLANTAS;
    }
    this.plantas = plantas;
  }

  /** Un edificio nuevo nace con cubierta y caseton (se pueden quitar); la baja, solo con sotanos. */
  private conLasDeSiempre(): void {
    if (this.plantas.length) return;
    for (const tipo of ['CUBIERTA', 'CASETON']) this.plantas.push(this.nueva(tipo, null));
  }

  /** Mas sotanos: por debajo (-3 debajo del -2); menos: se quitan los mas hondos que no esten en la
   *  ferralla. Con el primer sotano llega la planta baja y sin sotanos se va (se puede quitar a mano). */
  cambiarSotanos(valor: number | string): void {
    const antes = this.cuantos('SOTANO');
    this.cambiarCuantos('SOTANO', valor, 20);
    const ahora = this.cuantos('SOTANO');
    const baja = this.plantas.findIndex(p => p.tipo === 'BAJA');
    if (!antes && ahora && baja < 0) {
      this.anadir('BAJA');
    } else if (antes && !ahora && baja >= 0 && !this.tieneReal(baja)) {
      this.quitar(baja);
    }
  }

  /** Mas plantas: encima de la ultima; menos: se quitan las de arriba que no esten en la ferralla. */
  cambiarPlantas(valor: number | string): void {
    this.cambiarCuantos('PLANTA', valor, 150);
  }

  private cambiarCuantos(tipo: string, valor: number | string, maximo: number): void {
    const cuantas = Math.max(0, Math.min(maximo, Math.floor(Number(valor) || 0)));
    if (cuantas > 0) this.conLasDeSiempre();
    const plantas = [...this.plantas];
    let mismas = plantas.filter(p => p.tipo === tipo);
    while (mismas.length < cuantas) {
      const numero = Math.max(0, ...mismas.map(p => p.numero ?? 0)) + 1;
      this.plantas = plantas;
      plantas.push(this.nueva(tipo, numero));
      mismas = plantas.filter(p => p.tipo === tipo);
    }
    while (mismas.length > cuantas) {
      const ultima = mismas.reduce((a, b) => ((b.numero ?? 0) > (a.numero ?? 0) ? b : a));
      if (ultima.pastillas.some(x => x.real)) break;
      plantas.splice(plantas.indexOf(ultima), 1);
      mismas = plantas.filter(p => p.tipo === tipo);
    }
    this.ordenar(plantas);
  }

  anadir(tipo: string): void {
    this.ordenar([...this.plantas, this.nueva(tipo, null)]);
  }

  tieneReal(i: number): boolean {
    return this.plantas[i].pastillas.some(x => x.real);
  }

  /** Quitar una planta (un edificio que empieza en la planta 2, sin caseton...). */
  quitar(i: number): void {
    if (this.tieneReal(i)) return;
    const plantas = this.plantas.filter((_p, k) => k !== i);
    this.ordenar(plantas);
  }

  cambiarCodigo(i: number, valor: string): void {
    const codigo = (valor ?? '').trim();
    this.plantas[i].codigo = codigo;
    this.plantas[i].codigoEditado = codigo !== codigoPorDefecto(this.plantas[i].tipo, this.plantas[i].numero);
  }

  /** Lo que se da de cada pastilla: sus m² o sus modulos (los de lo que esta en la ferralla, los suyos). */
  cantidad(i: number, j: number): number | null {
    const pastilla = this.plantas[i].pastillas[j];
    return this.medida === 'metros' ? pastilla.metros : pastilla.modulos;
  }

  /** Los modulos de lo que ya esta en la ferralla no se cambian desde aqui. */
  bloqueada(i: number, j: number): boolean {
    return this.medida === 'modulos' && this.plantas[i].pastillas[j].real;
  }

  /** Los m² o modulos de una pastilla los heredan las plantas de encima del mismo tipo, con las
   *  mismas pastillas, que tenian lo mismo (una planta entera no es una pastilla de otra). */
  cambiarCantidad(i: number, j: number, valor: number | string | null): void {
    const cantidad = valor === null || valor === '' ? null : Math.max(0, Number(valor));
    const campo = this.medida === 'metros' ? 'metros' : 'modulos';
    const { tipo, pastillas } = this.plantas[i];
    const antes = pastillas[j][campo];
    pastillas[j][campo] = cantidad;
    heredar(this.plantas, i,
      p => (p.tipo === tipo && p.pastillas.length === pastillas.length && !p.pastillas[j]?.real ? p.pastillas[j]?.[campo] : undefined),
      p => (p.pastillas[j][campo] = cantidad), antes);
  }

  /** Cambiar cuantas pastillas: las de encima que tenian las mismas pasan a
   *  tener estas, con los mismos nombres y dias; lo de cada planta se reparte a partes iguales. */
  cambiarPastillas(i: number, valor: number | string): void {
    const cuantas = Math.max(1, Math.min(20, Math.floor(Number(valor) || 1)));
    const planta = this.plantas[i];
    const antes = planta.pastillas.length;
    if (cuantas === antes) return;
    planta.pastillas = this.conPastillas(planta.pastillas, cuantas, planta.pastillas);
    heredar(this.plantas, i, p => p.pastillas.length, p => (p.pastillas = this.conPastillas(p.pastillas, cuantas, planta.pastillas)), antes);
  }

  /** ``actuales`` con ``cuantas`` pastillas, nombradas y espaciadas como ``modelo``, y sus m² y modulos repartidos. */
  private conPastillas(actuales: FilaPastilla[], cuantas: number, modelo: FilaPastilla[]): FilaPastilla[] {
    const total = (campo: 'metros' | 'modulos'): number | null =>
      actuales.some(x => x[campo] !== null) ? actuales.reduce((suma, x) => suma + (x[campo] ?? 0), 0) : null;
    const metros = total('metros');
    const modulos = total('modulos');
    const lista: FilaPastilla[] = [];
    for (let j = 0; j < cuantas; j++) {
      const propia = actuales[j];
      const como = modelo[j];
      lista.push({
        id: propia?.id ?? null,
        real: propia?.real ?? false,
        proyecto: propia?.proyecto ?? null,
        fechaFerralla: propia?.fechaFerralla ?? null,
        nombre: como?.nombre ?? propia?.nombre ?? String(j + 1),
        dias: j === 0 ? 0 : como?.dias ?? propia?.dias ?? DIAS_ENTRE_PASTILLAS,
        metros: metros === null ? null : Math.round((metros / cuantas) * 100) / 100,
        modulos: modulos === null ? null : Math.floor(modulos / cuantas) + (j < modulos % cuantas ? 1 : 0),
      });
    }
    // Sin repetir nombres: los nuevos siguen la cuenta.
    const usados = new Set<string>();
    for (const [j, pastilla] of lista.entries()) {
      let nombre = pastilla.nombre;
      for (let n = j + 1; usados.has(nombre.toUpperCase()); n++) nombre = String(n);
      pastilla.nombre = nombre;
      usados.add(nombre.toUpperCase());
    }
    return lista;
  }

  /** El nombre de una pastilla lo heredan las plantas de encima que la llamaban igual. */
  cambiarNombre(i: number, j: number, valor: string): void {
    const nombre = (valor ?? '').trim();
    const antes = this.plantas[i].pastillas[j].nombre;
    this.plantas[i].pastillas[j].nombre = nombre;
    heredar(this.plantas, i, p => p.pastillas[j]?.nombre, p => (p.pastillas[j].nombre = nombre), antes);
  }

  cambiarDiasPastilla(i: number, j: number, valor: number | string): void {
    const dias = Math.max(0, Math.min(250, Math.floor(Number(valor) || 0)));
    const antes = this.plantas[i].pastillas[j].dias;
    this.plantas[i].pastillas[j].dias = dias;
    heredar(this.plantas, i, p => p.pastillas[j]?.dias, p => (p.pastillas[j].dias = dias), antes);
  }

  /** Dias laborables desde el inicio hasta la pastilla ``j`` de la planta ``i``. */
  private desfase(i: number, j: number): number {
    let total = 0;
    for (let k = 1; k <= i; k++) total += Number(this.plantas[k].dias) || 0;
    for (let k = 1; k <= j; k++) total += Number(this.plantas[i].pastillas[k].dias) || 0;
    return total;
  }

  fecha(i: number, j: number): string | null {
    return this.fechaInicio ? sumarLaborables(this.fechaInicio, this.desfase(i, j), this.festivos) : null;
  }

  /** Por superficie, los modulos que salen (lo que esta en la ferralla, los suyos). */
  modulos(i: number, j: number): number | null {
    const pastilla = this.plantas[i].pastillas[j];
    if (pastilla.real) return pastilla.modulos;
    // Sin superficie ni modulos previstos, nada (no un 0).
    return modulosDe(pastilla.metros) ?? (pastilla.modulos || null);
  }

  modulosPlanta(i: number): number | null {
    const cuentas = this.plantas[i].pastillas.map((_x, j) => this.modulos(i, j));
    return cuentas.some(c => c !== null) ? cuentas.reduce<number>((a, b) => a + (b ?? 0), 0) : null;
  }

  /** Los m² o modulos de toda la planta (con varias pastillas). */
  sumaPlanta(i: number): number | null {
    const cantidades = this.plantas[i].pastillas.map((_x, j) => this.cantidad(i, j));
    if (cantidades.every(c => c === null)) return null;
    return Math.round(cantidades.reduce<number>((a, b) => a + (b ?? 0), 0) * 100) / 100;
  }

  /** Como se llamara el forjado: lo que ya esta en la ferralla conserva su nombre. */
  proyecto(i: number, j: number): string {
    const planta = this.plantas[i];
    const pastilla = planta.pastillas[j];
    if (pastilla.real && pastilla.proyecto) return pastilla.proyecto;
    const base = `${this.nombre.trim() || 'EDIFICIO'}_${planta.codigo || codigoPorDefecto(planta.tipo, planta.numero)}`;
    return planta.pastillas.length > 1 ? `${base}_${pastilla.nombre}` : base;
  }

  get valido(): boolean {
    const parcela = this.parcela as unknown;
    const parcelaBien = parcela === null || parcela === '' || (Number.isInteger(Number(parcela)) && Number(parcela) >= 0);
    const codigos = this.plantas.map(p => p.codigo.toUpperCase());
    return NOMBRE_VALIDO.test(this.nombre.trim()) && this.usuario !== null && parcelaBien
      && (!this.plantas.length || !!this.fechaInicio)
      && new Set(codigos).size === codigos.length
      && this.plantas.every(p => NOMBRE_VALIDO.test(p.codigo) && p.codigo.length <= 30
        && p.pastillas.every(x => NOMBRE_VALIDO.test(x.nombre) && x.nombre.length <= 20));
  }

  private datos(): EdificioPlantas {
    const parcela = this.parcela as unknown;
    return {
      id: this.edificioId(),
      nombre: this.nombre.trim(),
      usuario: this.usuario,
      parcela_bastidores: parcela === null || parcela === '' ? null : Number(parcela),
      fecha_inicio: this.fechaInicio || null,
      en_estudio: this.enEstudio,
      medida: this.medida,
      plantas: this.plantas.map((p, i): PlantaEdificio => ({
        tipo: p.tipo, numero: p.numero, codigo: p.codigo, metros: null, dias: i ? Number(p.dias) || 0 : 0,
        pastillas: p.pastillas.map((x, j) => ({
          id: x.id, nombre: x.nombre, dias: j ? Number(x.dias) || 0 : 0, metros: x.metros, modulos: x.modulos,
        })),
      })),
    };
  }

  guardar(): void {
    if (!this.valido || this.ocupado()) return;
    this.guardando.set(true);
    this.error.set('');
    const id = this.edificioId();
    const peticion = id === null ? this.api.crearEdificioConPlantas(this.datos()) : this.api.guardarEdificioPlantas(id, this.datos());
    peticion.subscribe({
      next: () => {
        this.guardando.set(false);
        this.cerrado.emit(true);
      },
      error: err => {
        this.error.set(err?.error?.detail || 'No se pudo guardar el edificio.');
        this.guardando.set(false);
      },
    });
  }

  borrar(): void {
    const id = this.edificioId();
    const forjados = this.plantas.reduce((total, p) => total + p.pastillas.length, 0);
    if (id === null || this.ocupado()
      || !confirm(`¿Borrar el edificio ${this.nombre} y ${forjados === 1 ? 'su proyecto' : `sus ${forjados} proyectos`} en estudio?`)) return;
    this.guardando.set(true);
    this.error.set('');
    this.api.deleteEdificio(id).subscribe({
      next: () => {
        this.guardando.set(false);
        this.cerrado.emit(true);
      },
      error: err => {
        this.error.set(err?.error?.detail || 'No se pudo borrar el edificio.');
        this.guardando.set(false);
      },
    });
  }

  cancelar(): void {
    if (!this.guardando()) this.cerrado.emit(false);
  }
}
