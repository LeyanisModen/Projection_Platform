import { ChangeDetectionStrategy, ChangeDetectorRef, Component, OnInit, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { ApiService, EdificioPlantas, PlantaEdificio } from '../services/api.service';

// Superficie media de un modulo, como en el servidor (api/edificios.py).
export const METROS_POR_MODULO = 8.5;
// Una planta por semana y las pastillas de una planta cada 3 dias (laborables).
export const DIAS_ENTRE_PLANTAS = 5;
export const DIAS_ENTRE_PASTILLAS = 3;
const DIAS_SEMANA = ['dom', 'lun', 'mar', 'mié', 'jue', 'vie', 'sáb'];

/** Una pastilla en el editor: lo que se guarda y lo que ya se sabe de su forjado. */
export interface FilaPastilla {
  id: number | null;
  nombre: string;
  dias: number;
  /** El forjado ya esta en la ferralla: su nombre y sus modulos no cambian desde aqui. */
  real: boolean;
  proyecto: string | null;
  fechaFerralla: string | null;
  modulos: number | null;
}

export interface FilaPlanta {
  tipo: string;
  numero: number | null;
  etiqueta: string;
  nombre: string;
  metros: number | null;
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

/** Los cambios de una planta los heredan las siguientes que tenian lo mismo
 *  (crece con el edificio): de la planta ``desde`` en adelante, mientras
 *  ``valor`` de la siguiente sea ``antes``, se le pone ``despues``. */
export function heredar<T>(plantas: FilaPlanta[], desde: number, valor: (p: FilaPlanta) => T | undefined,
                           poner: (p: FilaPlanta) => void, antes: T): void {
  for (let i = desde + 1; i < plantas.length; i++) {
    if (valor(plantas[i]) !== antes) break;
    poner(plantas[i]);
  }
}

/**
 * Editor de edificios: nombre, ferralla, fecha de inicio y plantas; cada
 * planta con sus metros cuadrados y sus pastillas (cada pastilla es un
 * forjado). Las fechas van como dias laborables entre una y otra sumados al
 * inicio: al mover el inicio se mueve todo. Lo que se cambia en una planta lo
 * heredan las de encima que tenian lo mismo. Sirve para lo que esta en estudio
 * y para proyectos de verdad; se borra entero solo si todo esta en estudio.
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
        <label>Plantas
          <input type="number" class="field ee-corto" name="cuantas" min="0" max="200" step="1" [ngModel]="plantas.length"
            (ngModelChange)="cambiarCuantas($event)" [disabled]="ocupado()">
        </label>
        <label>Parcela (bastidores)
          <input type="number" class="field ee-corto" name="parcela" min="0" step="1" [(ngModel)]="parcela" placeholder="—" [disabled]="ocupado()">
        </label>
        @if (!edificioId()) {
        <label class="ee-check"><input type="checkbox" name="estudio" [(ngModel)]="enEstudio" [disabled]="ocupado()"> En estudio</label>
        }
      </div>

      @if (plantas.length) {
      <div class="ee-tabla" role="table" aria-label="Plantas del edificio">
        <div class="ee-fila ee-cabecera" role="row">
          <span role="columnheader">Planta</span><span role="columnheader">m²</span><span role="columnheader">Pastillas</span>
          <span role="columnheader">Días</span><span role="columnheader">Montaje</span><span role="columnheader" class="ee-num">Módulos</span>
          <span role="columnheader">Proyecto</span>
        </div>
        @for (planta of plantas; track $index; let i = $index) {
        <div class="ee-fila ee-planta" role="row">
          <span class="ee-nombre" role="cell">{{ planta.nombre }}</span>
          <span role="cell"><input type="number" class="field" min="0" step="1" [name]="'m' + i" [ngModel]="planta.metros"
            (ngModelChange)="cambiarMetros(i, $event)" [disabled]="ocupado()" [attr.aria-label]="'Metros cuadrados de ' + planta.nombre"></span>
          <span role="cell"><input type="number" class="field" min="1" max="20" step="1" [name]="'p' + i" [ngModel]="planta.pastillas.length"
            (ngModelChange)="cambiarPastillas(i, $event)" [disabled]="ocupado()" [attr.aria-label]="'Pastillas de ' + planta.nombre"></span>
          <span role="cell">
            @if (i) {
            <input type="number" class="field" min="0" max="250" step="1" [name]="'d' + i" [(ngModel)]="planta.dias"
              [disabled]="ocupado()" [attr.aria-label]="'Días laborables desde la planta anterior: ' + planta.nombre">
            } @else { <span class="meta">—</span> }
          </span>
          @if (planta.pastillas.length === 1) {
            <span role="cell">{{ diaCorto(fecha(i, 0)) }}@if (planta.pastillas[0].fechaFerralla; as suya) {<span class="meta"> · ferralla {{ diaCorto(suya) }}</span>}</span>
            <span role="cell" class="ee-num">{{ modulos(i, 0) ?? '—' }}</span>
            <span role="cell" class="ee-proyecto" [class.ee-estudio]="!planta.pastillas[0].real">{{ proyecto(i, 0) }}</span>
          } @else {
            <span role="cell"></span>
            <span role="cell" class="ee-num">{{ modulosPlanta(i) ?? '—' }}</span>
            <span role="cell"></span>
          }
        </div>
        @if (planta.pastillas.length > 1) {
          @for (pastilla of planta.pastillas; track $index; let j = $index) {
          <div class="ee-fila ee-pastilla" role="row">
            <span role="cell" class="ee-sangria">Pastilla</span>
            <span role="cell"><input type="text" class="field" maxlength="20" [name]="'n' + i + '-' + j" [ngModel]="pastilla.nombre"
              (ngModelChange)="cambiarNombre(i, j, $event)" [disabled]="ocupado()" [attr.aria-label]="'Nombre de la pastilla ' + (j + 1) + ' de ' + planta.nombre"></span>
            <span role="cell"></span>
            <span role="cell">
              @if (j) {
              <input type="number" class="field" min="0" max="250" step="1" [name]="'dp' + i + '-' + j" [ngModel]="pastilla.dias"
                (ngModelChange)="cambiarDiasPastilla(i, j, $event)" [disabled]="ocupado()"
                [attr.aria-label]="'Días laborables desde la pastilla anterior: ' + planta.nombre + ', pastilla ' + pastilla.nombre">
              } @else { <span class="meta">—</span> }
            </span>
            <span role="cell">{{ diaCorto(fecha(i, j)) }}@if (pastilla.fechaFerralla; as suya) {<span class="meta"> · ferralla {{ diaCorto(suya) }}</span>}</span>
            <span role="cell" class="ee-num">{{ modulos(i, j) ?? '—' }}</span>
            <span role="cell" class="ee-proyecto" [class.ee-estudio]="!pastilla.real">{{ proyecto(i, j) }}</span>
          </div>
          }
        }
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

  nombre = '';
  usuario: number | null = null;
  fechaInicio = '';
  parcela: number | null = null;
  enEstudio = true;
  borrable = true;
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
    this.plantas = datos.plantas.map(p => ({
      tipo: p.tipo ?? 'PLANTA',
      numero: p.numero,
      etiqueta: p.etiqueta ?? `P${p.numero}`,
      nombre: p.nombre ?? `Planta ${p.numero}`,
      metros: p.metros,
      dias: p.dias,
      pastillas: p.pastillas.map(x => ({
        id: x.id, nombre: x.nombre, dias: x.dias, real: x.en_estudio === false,
        proyecto: x.proyecto ?? null, fechaFerralla: x.fecha_ferralla ?? null, modulos: x.modulos ?? null,
      })),
    }));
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

  /** Mas plantas: copian la de abajo (superficie, pastillas y sus dias); menos: se quitan las de arriba. */
  cambiarCuantas(valor: number | string): void {
    const cuantas = Math.max(0, Math.min(200, Math.floor(Number(valor) || 0)));
    if (cuantas < this.plantas.length) {
      this.plantas = this.plantas.slice(0, cuantas);
      return;
    }
    const plantas = [...this.plantas];
    while (plantas.length < cuantas) {
      const abajo = plantas[plantas.length - 1];
      const numero = Math.max(0, ...plantas.filter(p => p.tipo === 'PLANTA').map(p => p.numero ?? 0)) + 1;
      plantas.push({
        tipo: 'PLANTA', numero, etiqueta: `P${numero}`, nombre: `Planta ${numero}`,
        metros: abajo?.metros ?? null,
        dias: plantas.length ? DIAS_ENTRE_PLANTAS : 0,
        pastillas: (abajo?.pastillas ?? [{ nombre: '1', dias: 0 }]).map((x, j) => ({
          id: null, nombre: x.nombre, dias: j ? x.dias : 0, real: false, proyecto: null, fechaFerralla: null, modulos: null,
        })),
      });
    }
    this.plantas = plantas;
  }

  cambiarMetros(i: number, valor: number | string | null): void {
    const antes = this.plantas[i].metros;
    const metros = valor === null || valor === '' ? null : Math.max(0, Number(valor));
    this.plantas[i].metros = metros;
    heredar(this.plantas, i, p => p.metros, p => (p.metros = metros), antes);
  }

  /** Cambiar cuantas pastillas: las de encima que tenian las mismas pasan a
   *  tener estas, con los mismos nombres y dias. */
  cambiarPastillas(i: number, valor: number | string): void {
    const cuantas = Math.max(1, Math.min(20, Math.floor(Number(valor) || 1)));
    const planta = this.plantas[i];
    const antes = planta.pastillas.length;
    if (cuantas === antes) return;
    planta.pastillas = this.conPastillas(planta.pastillas, cuantas, planta.pastillas);
    heredar(this.plantas, i, p => p.pastillas.length, p => (p.pastillas = this.conPastillas(p.pastillas, cuantas, planta.pastillas)), antes);
  }

  /** ``actuales`` con ``cuantas`` pastillas, nombradas y espaciadas como ``modelo``. */
  private conPastillas(actuales: FilaPastilla[], cuantas: number, modelo: FilaPastilla[]): FilaPastilla[] {
    const lista: FilaPastilla[] = [];
    for (let j = 0; j < cuantas; j++) {
      const propia = actuales[j];
      const como = modelo[j];
      lista.push({
        id: propia?.id ?? null,
        real: propia?.real ?? false,
        proyecto: propia?.proyecto ?? null,
        fechaFerralla: propia?.fechaFerralla ?? null,
        modulos: propia?.modulos ?? null,
        nombre: como?.nombre ?? propia?.nombre ?? String(j + 1),
        dias: j === 0 ? 0 : como?.dias ?? propia?.dias ?? DIAS_ENTRE_PASTILLAS,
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

  /** Los de lo que esta en estudio, por su superficie; los de lo que ya esta en la ferralla, los suyos. */
  modulos(i: number, j: number): number | null {
    const planta = this.plantas[i];
    const pastilla = planta.pastillas[j];
    if (pastilla.real) return pastilla.modulos;
    return modulosDe(planta.metros === null ? null : planta.metros / planta.pastillas.length) ?? pastilla.modulos;
  }

  modulosPlanta(i: number): number | null {
    const cuentas = this.plantas[i].pastillas.map((_x, j) => this.modulos(i, j));
    return cuentas.some(c => c !== null) ? cuentas.reduce<number>((a, b) => a + (b ?? 0), 0) : null;
  }

  /** Como se llamara el forjado: lo que ya esta en la ferralla conserva su nombre. */
  proyecto(i: number, j: number): string {
    const planta = this.plantas[i];
    const pastilla = planta.pastillas[j];
    if (pastilla.real && pastilla.proyecto) return pastilla.proyecto;
    const base = `${this.nombre.trim() || 'EDIFICIO'}_${planta.etiqueta}`;
    return planta.pastillas.length > 1 ? `${base}_${pastilla.nombre}` : base;
  }

  get valido(): boolean {
    const parcela = this.parcela as unknown;
    const parcelaBien = parcela === null || parcela === '' || (Number.isInteger(Number(parcela)) && Number(parcela) >= 0);
    return /^[A-Za-z0-9_-]+$/.test(this.nombre.trim()) && this.usuario !== null && parcelaBien
      && (!this.plantas.length || !!this.fechaInicio)
      && this.plantas.every(p => p.pastillas.every(x => /^[A-Za-z0-9-]{1,20}$/.test(x.nombre)));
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
      plantas: this.plantas.map((p, i): PlantaEdificio => ({
        tipo: p.tipo, numero: p.numero, metros: p.metros, dias: i ? Number(p.dias) || 0 : 0,
        pastillas: p.pastillas.map((x, j) => ({ id: x.id, nombre: x.nombre, dias: j ? Number(x.dias) || 0 : 0 })),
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
