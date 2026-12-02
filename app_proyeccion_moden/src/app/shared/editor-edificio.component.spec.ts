import { ChangeDetectorRef } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { vi } from 'vitest';

import { ApiService, EdificioPlantas } from '../services/api.service';
import { EditorEdificioComponent, diaCorto, modulosDe, sumarLaborables } from './editor-edificio.component';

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

  it('counts working days without weekends or the factory holidays', () => {
    const festivos = new Set(['2026-09-22']);
    expect(sumarLaborables('2026-09-14', 0, festivos)).toBe('2026-09-14');
    expect(sumarLaborables('2026-09-14', 5, festivos)).toBe('2026-09-21');
    expect(sumarLaborables('2026-09-21', 3, festivos)).toBe('2026-09-25');
    expect(diaCorto('2026-09-25')).toBe('vie 25/09');
    expect(modulosDe(85)).toBe(10);
    expect(modulosDe(null)).toBeNull();
  });

  it('builds a new building: what changes in a floor goes up to the ones above that had the same', () => {
    crear(null);
    expect(api.getFestivosFerralla).toHaveBeenCalledWith(7);
    componente.nombre = 'ARKAIATE';
    componente.fechaInicio = '2026-09-14';
    componente.cambiarCuantas(4);
    expect(componente.plantas.map(p => [p.nombre, p.dias, p.pastillas.length])).toEqual([
      ['Planta 1', 0, 1], ['Planta 2', 5, 1], ['Planta 3', 5, 1], ['Planta 4', 5, 1],
    ]);
    // Los metros de la planta 1 los heredan todas; los de la 3, de ahi para arriba.
    componente.cambiarMetros(0, 170);
    componente.cambiarMetros(2, 85);
    expect(componente.plantas.map(p => p.metros)).toEqual([170, 170, 85, 85]);
    // Dos pastillas desde la planta 2: crece con el edificio.
    componente.cambiarPastillas(1, 2);
    expect(componente.plantas.map(p => p.pastillas.map(x => x.nombre))).toEqual([['1'], ['1', '2'], ['1', '2'], ['1', '2']]);
    // El nombre de una pastilla, igual en las de encima; la 3 con otro nombre corta la herencia.
    componente.cambiarNombre(2, 1, 'X');
    componente.cambiarNombre(1, 1, 'B');
    expect(componente.plantas.map(p => p.pastillas.map(x => x.nombre))).toEqual([['1'], ['1', 'B'], ['1', 'X'], ['1', 'X']]);
    componente.cambiarDiasPastilla(1, 1, 2);
    expect(componente.plantas.map(p => p.pastillas[1]?.dias ?? null)).toEqual([null, 2, 2, 2]);

    // Fechas: laborables desde el inicio, sin el festivo; modulos por la superficie.
    fixture.debugElement.injector.get(ChangeDetectorRef).markForCheck();
    fixture.detectChanges();
    expect(componente.fecha(1, 0)).toBe('2026-09-21');
    expect(componente.fecha(1, 1)).toBe('2026-09-24');
    expect(componente.fecha(2, 0)).toBe('2026-09-29');
    expect([componente.modulos(0, 0), componente.modulos(1, 0), componente.modulos(2, 1)]).toEqual([20, 10, 5]);
    expect([componente.proyecto(0, 0), componente.proyecto(1, 1), componente.proyecto(3, 1)])
      .toEqual(['ARKAIATE_P1', 'ARKAIATE_P2_B', 'ARKAIATE_P4_X']);
    const filas = Array.from(el().querySelectorAll('.ee-fila.ee-pastilla'));
    expect(filas.length).toBe(6);
    expect(texto(filas[1])).toContain('jue 24/09');

    // Quitar plantas quita las de arriba.
    componente.cambiarCuantas(3);
    expect(componente.plantas.length).toBe(3);
    expect(componente.valido).toBe(true);
    componente.guardar();
    expect(api.crearEdificioConPlantas).toHaveBeenCalledWith({
      id: null, nombre: 'ARKAIATE', usuario: 7, parcela_bastidores: null, fecha_inicio: '2026-09-14', en_estudio: true,
      plantas: [
        { tipo: 'PLANTA', numero: 1, metros: 170, dias: 0, pastillas: [{ id: null, nombre: '1', dias: 0 }] },
        { tipo: 'PLANTA', numero: 2, metros: 170, dias: 5, pastillas: [{ id: null, nombre: '1', dias: 0 }, { id: null, nombre: 'B', dias: 2 }] },
        { tipo: 'PLANTA', numero: 3, metros: 85, dias: 5, pastillas: [{ id: null, nombre: '1', dias: 0 }, { id: null, nombre: 'X', dias: 2 }] },
      ],
    });
  });

  it('edits a building: moving the start moves everything and what is at the factory keeps its name', () => {
    const datos: EdificioPlantas = {
      id: 30, nombre: 'ESNABIDE_27', usuario: 7, parcela_bastidores: 12, fecha_inicio: '2026-09-14', en_estudio: false,
      plantas: [
        { tipo: 'BAJA', numero: null, etiqueta: 'PB', nombre: 'Planta baja', metros: 420, dias: 0, pastillas: [
          { id: 1, nombre: '1', dias: 0, proyecto: 'ESNABIDE_27_PB', en_estudio: false, modulos: 48, fecha_ferralla: '2026-09-15' },
        ] },
        { tipo: 'PLANTA', numero: 1, etiqueta: 'P1', nombre: 'Planta 1', metros: 420, dias: 5, pastillas: [
          { id: 2, nombre: '1', dias: 0, proyecto: 'ESNABIDE_27_P1', en_estudio: true, modulos: 49 },
        ] },
      ],
    };
    api.getEdificioPlantas.mockReturnValue(of(datos));
    crear(30);
    expect(api.getEdificioPlantas).toHaveBeenCalledWith(30);
    expect(componente.fecha(1, 0)).toBe('2026-09-21');
    componente.fechaInicio = '2026-09-21';
    componente.nombre = 'ESNA27';
    fixture.debugElement.injector.get(ChangeDetectorRef).markForCheck();
    fixture.detectChanges();
    expect(componente.fecha(1, 0)).toBe('2026-09-29');
    // Lo que esta en la ferralla conserva su nombre y sus modulos; lo en estudio, se renombra.
    expect([componente.proyecto(0, 0), componente.proyecto(1, 0)]).toEqual(['ESNABIDE_27_PB', 'ESNA27_P1']);
    expect([componente.modulos(0, 0), componente.modulos(1, 0)]).toEqual([48, 49]);
    expect(texto(el().querySelector('.ee-planta'))).toContain('ferralla mar 15/09');
    // Con algo en la ferralla no se borra entero.
    expect(el().querySelector('.ee-borrar')).toBeNull();
    // Una planta mas copia la de arriba y se numera tras la ultima.
    componente.cambiarCuantas(3);
    expect(componente.plantas[2]).toEqual(expect.objectContaining({ nombre: 'Planta 2', etiqueta: 'P2', metros: 420, dias: 5 }));
    componente.guardar();
    const [id, cuerpo] = api.guardarEdificioPlantas.mock.calls[0] as [number, EdificioPlantas];
    expect(id).toBe(30);
    expect(cuerpo.plantas.map(p => [p.tipo, p.numero, p.pastillas.map(x => x.id)])).toEqual([
      ['BAJA', null, [1]], ['PLANTA', 1, [2]], ['PLANTA', 2, [null]],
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
