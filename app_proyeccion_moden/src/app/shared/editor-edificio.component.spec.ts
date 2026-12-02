import { ChangeDetectorRef } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { vi } from 'vitest';

import { ApiService, EdificioPlantas } from '../services/api.service';
import {
  EditorEdificioComponent, codigoPorDefecto, diaCorto, modulosDe, nombrePlanta, ordenPlanta, sumarLaborables,
} from './editor-edificio.component';

describe('EditorEdificioComponent', () => {
  let fixture: ComponentFixture<EditorEdificioComponent>;
  let componente: EditorEdificioComponent;
  let api: {
    getFestivosFerralla: ReturnType<typeof vi.fn>; getEdificioPlantas: ReturnType<typeof vi.fn>;
    crearEdificioConPlantas: ReturnType<typeof vi.fn>; guardarEdificioPlantas: ReturnType<typeof vi.fn>;
    deleteEdificio: ReturnType<typeof vi.fn>;
  };
  const el = (): HTMLElement => fixture.nativeElement;
  const texto = (nodo: Element | null | undefined): string => nodo?.textContent?.replace(/\s+/g, ' ').trim() ?? '';
  const filas = () => componente.plantas.map(p => nombrePlanta(p.tipo, p.numero));
  const pintar = () => {
    fixture.debugElement.injector.get(ChangeDetectorRef).markForCheck();
    fixture.detectChanges();
  };

  function crear(edificioId: number | null): void {
    fixture = TestBed.createComponent(EditorEdificioComponent);
    fixture.componentRef.setInput('edificioId', edificioId);
    fixture.componentRef.setInput('ferrallas', [{ id: 7, nombre: 'Sanchos' }, { id: 8, nombre: 'Europa' }]);
    fixture.componentRef.setInput('ferralla', 7);
    componente = fixture.componentInstance;
    fixture.detectChanges();
  }

  beforeEach(async () => {
    api = {
      // El martes 22/09 es festivo de la ferralla.
      getFestivosFerralla: vi.fn().mockReturnValue(of(['2026-09-22'])),
      getEdificioPlantas: vi.fn(),
      crearEdificioConPlantas: vi.fn().mockReturnValue(of({})),
      guardarEdificioPlantas: vi.fn().mockReturnValue(of({})),
      deleteEdificio: vi.fn().mockReturnValue(of(undefined)),
    };
    await TestBed.configureTestingModule({
      imports: [EditorEdificioComponent],
      providers: [{ provide: ApiService, useValue: api }],
    }).compileComponents();
  });

  it('counts working days, names floors and their code, and orders them from the bottom up', () => {
    const festivos = new Set(['2026-09-22']);
    expect(sumarLaborables('2026-09-14', 0, festivos)).toBe('2026-09-14');
    expect(sumarLaborables('2026-09-14', 5, festivos)).toBe('2026-09-21');
    expect(sumarLaborables('2026-09-21', 3, festivos)).toBe('2026-09-25');
    expect(diaCorto('2026-09-25')).toBe('vie 25/09');
    expect(modulosDe(85)).toBe(10);
    expect(modulosDe(null)).toBeNull();
    expect([nombrePlanta('SOTANO', 2), nombrePlanta('BAJA', null), nombrePlanta('PLANTA', 3), nombrePlanta('CASETON', null)])
      .toEqual(['Sótano -2', 'Planta baja', 'Planta 3', 'Casetón']);
    expect([codigoPorDefecto('SOTANO', 1), codigoPorDefecto('BAJA', null), codigoPorDefecto('PLANTA', 3), codigoPorDefecto('CUBIERTA', null),
      codigoPorDefecto('CASETON', null)])
      .toEqual(['PS1', 'PB', 'P3', 'CUB', 'CAS']);
    const orden = [['CASETON', null], ['PLANTA', 2], ['SOTANO', 1], ['BAJA', null], ['SOTANO', 2], ['CUBIERTA', null]] as const;
    expect([...orden].sort((a, b) => ordenPlanta(a[0], a[1]) - ordenPlanta(b[0], b[1])).map(([t, n]) => nombrePlanta(t, n)))
      .toEqual(['Sótano -2', 'Sótano -1', 'Planta baja', 'Planta 2', 'Cubierta', 'Casetón']);
  });

  it('asks how many basements and floors: basements, ground floor only with basements, floors, roof and roof house', () => {
    crear(null);
    expect(api.getFestivosFerralla).toHaveBeenCalledWith(7);
    componente.cambiarPlantas(3);
    // Sin sotanos no hay planta baja.
    expect(filas()).toEqual(['Planta 1', 'Planta 2', 'Planta 3', 'Cubierta', 'Casetón']);
    expect(componente.plantas.map(p => p.dias)).toEqual([0, 5, 5, 5, 5]);
    componente.cambiarSotanos(2);
    expect(filas()).toEqual(['Sótano -2', 'Sótano -1', 'Planta baja', 'Planta 1', 'Planta 2', 'Planta 3', 'Cubierta', 'Casetón']);
    expect(componente.plantas.map(p => p.codigo)).toEqual(['PS2', 'PS1', 'PB', 'P1', 'P2', 'P3', 'CUB', 'CAS']);
    // Sotano si, baja no: se quita a mano y se puede volver a poner.
    componente.quitar(2);
    expect(componente.faltan()).toEqual(['BAJA']);
    componente.anadir('BAJA');
    expect(filas()[2]).toBe('Planta baja');
    // Sin sotanos, la baja se va con ellos.
    componente.cambiarSotanos(0);
    expect(filas()).toEqual(['Planta 1', 'Planta 2', 'Planta 3', 'Cubierta', 'Casetón']);
    // Un edificio que empieza en la planta 2 y sin caseton.
    componente.quitar(0);
    componente.quitar(3);
    expect(filas()).toEqual(['Planta 2', 'Planta 3', 'Cubierta']);
    expect(componente.plantas[0].dias).toBe(0);
    expect(componente.faltan()).toEqual(['CASETON']);
    // Mas plantas, encima de la ultima.
    componente.cambiarPlantas(3);
    expect(filas()).toEqual(['Planta 2', 'Planta 3', 'Planta 4', 'Cubierta']);
    pintar();
    expect(el().querySelectorAll('.ee-fila.ee-planta').length).toBe(4);
    expect(Array.from(el().querySelectorAll('.ee-anadir button')).map(texto)).toEqual(['Casetón']);
  });

  it('gives each slab its m² or modules, split among the pours of a floor and passed up to the same kind of floor', () => {
    crear(null);
    componente.nombre = 'ZORROZAURRE.1';
    componente.fechaInicio = '2026-09-14';
    componente.cambiarPlantas(3);
    componente.cambiarCantidad(0, 0, 340);
    // Las plantas lo heredan; la cubierta (otro tipo), no.
    expect(componente.plantas.map(p => p.pastillas[0].metros)).toEqual([340, 340, 340, null, null]);
    componente.cambiarCantidad(3, 0, 85);
    // Dos pastillas desde la planta 2: crece con el edificio y la superficie se reparte en cada planta.
    componente.cambiarPastillas(1, 2);
    expect(componente.plantas.map(p => p.pastillas.map(x => [x.nombre, x.metros]))).toEqual([
      [['1', 340]], [['1', 170], ['2', 170]], [['1', 170], ['2', 170]], [['1', 42.5], ['2', 42.5]], [['1', null], ['2', null]],
    ]);
    // Cada pastilla con lo suyo: no tienen que ser iguales.
    componente.cambiarCantidad(1, 0, 255);
    componente.cambiarCantidad(1, 1, 85);
    expect(componente.plantas[2].pastillas.map(x => x.metros)).toEqual([255, 85]);
    expect([componente.modulos(1, 0), componente.modulos(1, 1), componente.sumaPlanta(1), componente.modulosPlanta(1)]).toEqual([30, 10, 340, 40]);
    componente.cambiarNombre(1, 1, 'B.2');
    expect(componente.plantas.map(p => p.pastillas[1]?.nombre ?? null)).toEqual([null, 'B.2', 'B.2', 'B.2', 'B.2']);
    componente.cambiarDiasPastilla(1, 1, 2);
    componente.cambiarCodigo(4, 'CASETON');

    // Fechas: laborables desde el inicio, sin el festivo.
    expect([componente.fecha(1, 0), componente.fecha(1, 1), componente.fecha(2, 0)]).toEqual(['2026-09-21', '2026-09-24', '2026-09-29']);
    expect([componente.proyecto(0, 0), componente.proyecto(1, 1), componente.proyecto(4, 0)])
      .toEqual(['ZORROZAURRE.1_P1', 'ZORROZAURRE.1_P2_B.2', 'ZORROZAURRE.1_CASETON_1']);

    // Por modulos, si ya se saben: el mismo reparto con lo suyo.
    componente.medida = 'modulos';
    componente.cambiarCantidad(0, 0, 40);
    expect(componente.plantas.map(p => p.pastillas[0].modulos)).toEqual([40, null, null, null, null]);
    pintar();
    expect(texto(el().querySelector('.ee-cabecera'))).toContain('Módulos');
    expect(componente.valido).toBe(true);
    componente.guardar();
    const cuerpo = api.crearEdificioConPlantas.mock.calls[0][0] as EdificioPlantas;
    expect([cuerpo.nombre, cuerpo.medida, cuerpo.usuario, cuerpo.fecha_inicio]).toEqual(['ZORROZAURRE.1', 'modulos', 7, '2026-09-14']);
    expect(cuerpo.plantas.map(p => [p.tipo, p.numero, p.codigo, p.dias, p.pastillas.map(x => [x.nombre, x.dias, x.metros, x.modulos])])).toEqual([
      ['PLANTA', 1, 'P1', 0, [['1', 0, 340, 40]]],
      ['PLANTA', 2, 'P2', 5, [['1', 0, 255, null], ['B.2', 2, 85, null]]],
      ['PLANTA', 3, 'P3', 5, [['1', 0, 255, null], ['B.2', 2, 85, null]]],
      ['CUBIERTA', null, 'CUB', 5, [['1', 0, 42.5, null], ['B.2', 2, 42.5, null]]],
      ['CASETON', null, 'CASETON', 5, [['1', 0, null, null], ['B.2', 2, null, null]]],
    ]);
  });

  it('edits a building: moving the start moves everything and what is at the factory keeps its name and modules', () => {
    const datos: EdificioPlantas = {
      id: 30, nombre: 'ESNABIDE_27', usuario: 7, parcela_bastidores: 12, fecha_inicio: '2026-09-14', en_estudio: false, medida: 'metros',
      plantas: [
        { tipo: 'PLANTA', numero: 1, codigo: 'P1', metros: 420, dias: 0, pastillas: [
          { id: 1, nombre: '1', dias: 0, metros: 420, proyecto: 'ESNABIDE_27_P1', en_estudio: false, modulos: 48, fecha_ferralla: '2026-09-15' },
        ] },
        { tipo: 'PLANTA', numero: 2, codigo: 'P2', metros: 420, dias: 5, pastillas: [
          { id: 2, nombre: '1', dias: 0, metros: 420, proyecto: 'ESNABIDE_27_P2', en_estudio: true, modulos: 49 },
        ] },
      ],
    };
    api.getEdificioPlantas.mockReturnValue(of(datos));
    crear(30);
    expect(api.getEdificioPlantas).toHaveBeenCalledWith(30);
    expect(componente.fecha(1, 0)).toBe('2026-09-21');
    componente.fechaInicio = '2026-09-21';
    componente.nombre = 'ESNA27';
    pintar();
    expect(componente.fecha(1, 0)).toBe('2026-09-29');
    expect([componente.proyecto(0, 0), componente.proyecto(1, 0)]).toEqual(['ESNABIDE_27_P1', 'ESNA27_P2']);
    expect([componente.modulos(0, 0), componente.modulos(1, 0)]).toEqual([48, 49]);
    expect(texto(el().querySelector('.ee-planta'))).toContain('ferralla mar 15/09');
    // Lo que esta en la ferralla no se quita ni se borra el edificio.
    expect(Array.from(el().querySelectorAll('.ee-planta')).map(f => !!f.querySelector('.ee-quitar'))).toEqual([false, true]);
    expect(el().querySelector('.ee-borrar')).toBeNull();
    // Por modulos, los suyos no se tocan.
    componente.medida = 'modulos';
    expect([componente.bloqueada(0, 0), componente.bloqueada(1, 0)]).toEqual([true, false]);
    // A uno que ya existe no se le ponen solas cubierta y caseton: se ofrecen.
    componente.cambiarPlantas(3);
    expect(filas()).toEqual(['Planta 1', 'Planta 2', 'Planta 3']);
    expect(componente.faltan()).toEqual(['CUBIERTA', 'CASETON']);
    componente.guardar();
    const [id, cuerpo] = api.guardarEdificioPlantas.mock.calls[0] as [number, EdificioPlantas];
    expect(id).toBe(30);
    expect(cuerpo.plantas.map(p => [p.tipo, p.numero, p.pastillas.map(x => x.id)])).toEqual([
      ['PLANTA', 1, [1]], ['PLANTA', 2, [2]], ['PLANTA', 3, [null]],
    ]);
  });

  it('deletes a building that is all under study, asking first', () => {
    api.getEdificioPlantas.mockReturnValue(of({
      id: 31, nombre: 'TORRE', usuario: 7, parcela_bastidores: null, fecha_inicio: '2027-01-11', en_estudio: true,
      plantas: [{ tipo: 'PLANTA', numero: 1, metros: 85, dias: 0, pastillas: [{ id: 5, nombre: '1', dias: 0, en_estudio: true }] }],
    } satisfies EdificioPlantas));
    crear(31);
    const cerrado = vi.fn();
    componente.cerrado.subscribe(cerrado);
    const confirmar = vi.spyOn(window, 'confirm').mockReturnValue(false);
    (el().querySelector('.ee-borrar') as HTMLButtonElement).click();
    expect(confirmar).toHaveBeenCalledWith('¿Borrar el edificio TORRE y su proyecto en estudio?');
    expect(api.deleteEdificio).not.toHaveBeenCalled();
    confirmar.mockReturnValue(true);
    (el().querySelector('.ee-borrar') as HTMLButtonElement).click();
    expect(api.deleteEdificio).toHaveBeenCalledWith(31);
    expect(cerrado).toHaveBeenCalledWith(true);
    confirmar.mockRestore();
  });
});
