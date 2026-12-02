import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Router, provideRouter } from '@angular/router';
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';

import { ProyectosComponent, categoriaDe } from './proyectos.component';

describe('ProyectosComponent — alta de proyecto', () => {
  let fixture: ComponentFixture<ProyectosComponent>;
  let component: ProyectosComponent;
  let http: HttpTestingController;
  let navigate: ReturnType<typeof vi.fn>;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [ProyectosComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
    navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true) as any;
    fixture = TestBed.createComponent(ProyectosComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
    http.expectOne('/api/users/').flush({results: [{id: 9, url: '/api/users/9/', username: 'europapl5', first_name: 'Europa'}], next: null, count: 1});
    http.expectOne('/api/proyectos/').flush({results: [], next: null, count: 0});
    fixture.detectChanges();
  });

  afterEach(() => {
    localStorage.removeItem('admin-proyectos-ocultos');
    http.verify();
  });

  it('enseña u oculta los proyectos en estudio, por empezar, en fabricación y fabricados, y lo recuerda', () => {
    const p = (id: number, nombre: string, extra: Record<string, unknown> = {}) =>
      ({ id, nombre, usuario: '/api/users/9/', modulos_count: 10, modulos_completados: 0, ...extra }) as any;
    const plan = (estado: string) => ({ planificacion: { estado } });
    component.users = [{ id: 9, url: '/api/users/9/', username: 'europapl5', first_name: 'Europa' } as any];
    component.projects = [
      p(1, 'ESTUDIO', { fantasma: true, modulos_count: 0 }),
      p(2, 'NUEVO', plan('PLANIFICADO')),
      p(3, 'A_MEDIAS', { modulos_completados: 4, ...plan('PLANIFICADO') }),
      p(4, 'HECHO', { modulos_completados: 10, ...plan('COMPLETADO') }),
      // Todo lo subido hecho, pero faltan modulos por subir: aun se fabrica.
      p(5, 'FALTAN_POR_SUBIR', { modulos_completados: 10, ...plan('PLANIFICADO') }),
      p(6, 'ARCHIVADO', { archivado_at: '2026-10-01T10:00:00Z', ...plan('ARCHIVADO') }),
    ];
    expect(component.projects.map(categoriaDe)).toEqual(['estudio', 'por_empezar', 'fabricando', 'fabricado', 'fabricando', 'fabricado']);
    component.groupProjects();
    fixture.componentRef.changeDetectorRef.markForCheck();
    fixture.detectChanges();
    const el: HTMLElement = fixture.nativeElement;
    const texto = (nodo: Element) => nodo.textContent!.replace(/\s+/g, ' ').trim();
    const nombres = () => Array.from(el.querySelectorAll('.project-name')).map(n => texto(n).replace('En estudio', ''));
    expect(Array.from(el.querySelectorAll('.filtro')).map(texto)).toEqual(['En estudio 1', 'Por empezar 1', 'En fabricación 2', 'Fabricados 2']);
    expect(nombres()).toEqual(['ESTUDIO', 'NUEVO', 'A_MEDIAS', 'HECHO', 'FALTAN_POR_SUBIR', 'ARCHIVADO']);
    // El nombre en el color de lo que es; las casillas del filtro, igual (hacen de leyenda).
    const color = (n: Element) => ['en-estudio', 'en-fabricacion', 'fabricado'].find(c => n.classList.contains(c)) ?? 'normal';
    expect(Array.from(el.querySelectorAll('.project-name')).map(color))
      .toEqual(['en-estudio', 'normal', 'en-fabricacion', 'fabricado', 'en-fabricacion', 'fabricado']);
    expect(Array.from(el.querySelectorAll('.filtro')).map(f => f.className.replace('filtro', '').trim()))
      .toEqual(['filtro-estudio', 'filtro-por_empezar', 'filtro-fabricando', 'filtro-fabricado']);

    // Solo lo que se esta fabricando.
    const casillas = () => Array.from(el.querySelectorAll('.filtro input')) as HTMLInputElement[];
    for (const indice of [0, 1, 3]) {
      casillas()[indice].click();
      fixture.detectChanges();
    }
    expect(nombres()).toEqual(['A_MEDIAS', 'FALTAN_POR_SUBIR']);
    expect(casillas().map(c => c.checked)).toEqual([false, false, true, false]);
    // La ferralla dice cuantos se ven de los que tiene; los archivados, sin ninguno, desaparecen.
    expect(Array.from(el.querySelectorAll('.group-title')).map(g => texto(g.querySelector('.group-name')!) + ' ' + texto(g.querySelector('.meta')!)))
      .toEqual(['Europa 2 de 5 proyectos']);

    // Se recuerda al volver a la pagina.
    expect(JSON.parse(localStorage.getItem('admin-proyectos-ocultos')!).sort()).toEqual(['estudio', 'fabricado', 'por_empezar']);
    casillas()[2].click();
    fixture.detectChanges();
    expect(Array.from(el.querySelectorAll('.projects .meta')).map(texto)).toEqual(['Ningún proyecto con estos filtros.']);
  });

  it('lista solo las ferrallas con proyectos, los sin ferralla primero', () => {
    component.users = [
      { id: 9, url: '/api/users/9/', username: 'europapl5', first_name: 'Europa' } as any,
      { id: 3, url: '/api/users/3/', username: 'vacia', first_name: 'Sin nada' } as any,
    ];
    component.projects = [
      { id: 1, nombre: 'Con ferralla', usuario: '/api/users/9/' } as any,
      { id: 2, nombre: 'Suelto', usuario: null } as any,
    ];
    component.groupProjects();
    expect(component.groupedProjects.map(g => [g.username, g.projects.length])).toEqual([['Sin ferralla', 1], ['Europa', 1]]);
  });

  it('abre el editor de edificios para uno nuevo y desde la cabecera de cada edificio, y recarga al guardar', () => {
    component.users = [{ id: 9, url: '/api/users/9/', username: 'europapl5', first_name: 'Europa' } as any];
    component.projects = [
      { id: 1, nombre: 'ARKAIATE_P1', usuario: '/api/users/9/', edificio: 40, edificio_nombre: 'ARKAIATE' } as any,
    ];
    component.groupProjects();
    fixture.componentRef.changeDetectorRef.markForCheck();
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;

    (el.querySelector('.nuevo-edificio') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(el.querySelector('app-editor-edificio')).not.toBeNull();
    // Uno nuevo: la primera ferralla y sus festivos.
    http.expectOne('/api/edificios/festivos/?usuario=9').flush([]);
    component.cerrarEditor(false);
    expect(el.querySelector('app-editor-edificio')).toBeNull();

    (el.querySelector('.edificio-title .editar-edificio') as HTMLButtonElement).click();
    fixture.detectChanges();
    http.expectOne('/api/edificios/40/plantas/').flush({
      id: 40, nombre: 'ARKAIATE', usuario: 9, parcela_bastidores: null, fecha_inicio: null, en_estudio: false, plantas: [],
    });
    http.expectOne('/api/edificios/festivos/?usuario=9').flush([]);
    component.cerrarEditor(true);
    expect(el.querySelector('app-editor-edificio')).toBeNull();
    http.expectOne('/api/users/').flush({ results: [], next: null, count: 0 });
    http.expectOne('/api/proyectos/').flush({ results: [], next: null, count: 0 });
  });

  it('enseña la lista de control de cada proyecto en su fila, alineada con la lista maestra', () => {
    const paso = (id: number, definicion: number | null, titulo: string, orden: number, extra: Record<string, unknown> = {}) =>
      ({ id, definicion, titulo, orden, completado: false, fecha_limite: null, completado_at: null, ...extra });
    component.users = [{ id: 9, url: '/api/users/9/', username: 'europapl5', first_name: 'Europa' } as any];
    component.projects = [
      { id: 1, nombre: 'P1', usuario: '/api/users/9/', checks_total: 3, checks_completados: 1, checks_resumen: [
        paso(11, 100, 'Planos', 1, { completado: true, completado_at: '2026-10-12T09:00:00+02:00' }),
        paso(12, 200, 'Geometría', 2, { fecha_limite: '2020-01-10' }),
        paso(13, null, 'Revisar vigas', 5),
      ] } as any,
      // Sin la copia de Planos: su casilla queda vacia para no descolocar las columnas.
      { id: 2, nombre: 'P2', usuario: '/api/users/9/', checks_total: 1, checks_completados: 0, checks_resumen: [
        paso(21, 200, 'Geometría', 2, { fecha_limite: '2099-01-10' }),
      ] } as any,
    ];
    component.groupProjects();
    fixture.componentRef.changeDetectorRef.markForCheck();
    fixture.detectChanges();
    const filas = Array.from(fixture.nativeElement.querySelectorAll('.project-row')) as HTMLElement[];
    const cajas = (fila: HTMLElement) => Array.from(fila.querySelectorAll('.check-box')) as HTMLElement[];
    expect(cajas(filas[0]).map(c => c.getAttribute('title'))).toEqual([
      'Planos · hecho el 12/10/2026', 'Geometría · vencido el 10/01/2020', 'Revisar vigas · pendiente',
    ]);
    expect(cajas(filas[0]).map(c => [c.classList.contains('is-done'), c.classList.contains('is-late')]))
      .toEqual([[true, false], [false, true], [false, false]]);
    expect(cajas(filas[1]).map(c => c.classList.contains('is-none'))).toEqual([true, false]);
    expect(cajas(filas[1])[1].getAttribute('title')).toBe('Geometría · antes del 10/01/2099');
    expect(filas[0].querySelector('.project-checks')?.getAttribute('aria-label')).toBe('Lista de control: 1 de 3 hechos');
  });

  it('pide solo nombre, ferralla y si es fantasma (que necesita ferralla)', async () => {
    component.toggleForm();
    fixture.detectChanges();
    await fixture.whenStable();
    const form: HTMLElement = fixture.nativeElement.querySelector('.new-project');
    const crear = () => form.querySelector('button[type=submit]') as HTMLButtonElement;
    expect(form.querySelectorAll('input, select').length).toBe(3);
    expect(crear().disabled).toBe(true);
    // Se puede marcar antes de elegir la ferralla: entonces la pide.
    expect((form.querySelector('input[name=fantasma]') as HTMLInputElement).disabled).toBe(false);
    component.newProject = { nombre: 'Torre Sur', usuario: null, fantasma: true };
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const ferralla = form.querySelector('select') as HTMLSelectElement;
    expect(ferralla.classList.contains('is-missing')).toBe(true);
    expect(ferralla.options[0].textContent?.trim()).toBe('Elige la ferralla');
    expect(crear().disabled).toBe(true);
    component.createProyecto();
    http.expectNone('/api/proyectos/');
  });

  it('crea con el nombre y salta al detalle del proyecto nuevo', () => {
    component.toggleForm();
    component.newProject = { nombre: '  Torre Norte ', usuario: '/api/users/9/', fantasma: false };
    component.createProyecto();

    const request = http.expectOne('/api/proyectos/');
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({ nombre: 'Torre Norte', usuario: '/api/users/9/', fantasma: false });
    request.flush({ id: 42, nombre: 'Torre Norte', usuario: '/api/users/9/' });

    expect(navigate).toHaveBeenCalledWith(['/admin-dashboard/proyectos', 42]);
    expect(component.loading).toBe(false);
  });

  it('sin ferralla envía usuario nulo y no crea con el nombre vacío', () => {
    component.toggleForm();
    component.newProject = { nombre: '   ', usuario: null, fantasma: false };
    component.createProyecto();
    http.expectNone('/api/proyectos/');

    component.newProject = { nombre: 'Solo nombre', usuario: null, fantasma: false };
    component.createProyecto();
    const request = http.expectOne('/api/proyectos/');
    expect(request.request.body).toEqual({ nombre: 'Solo nombre', usuario: null, fantasma: false });
    request.flush({ id: 43, nombre: 'Solo nombre', usuario: null });
    expect(navigate).toHaveBeenCalledWith(['/admin-dashboard/proyectos', 43]);
  });

  it('crea un fantasma sobre una ferralla', () => {
    component.toggleForm();
    component.newProject = { nombre: 'Torre Sur', usuario: '/api/users/9/', fantasma: true };
    component.createProyecto();
    const request = http.expectOne('/api/proyectos/');
    expect(request.request.body).toEqual({ nombre: 'Torre Sur', usuario: '/api/users/9/', fantasma: true });
    request.flush({ id: 44, nombre: 'Torre Sur', usuario: '/api/users/9/', fantasma: true });
    expect(navigate).toHaveBeenCalledWith(['/admin-dashboard/proyectos', 44]);
  });

  it('muestra el error de la API y se queda en el formulario', () => {
    component.toggleForm();
    component.newProject = { nombre: 'Repetido', usuario: null, fantasma: false };
    component.createProyecto();
    http.expectOne('/api/proyectos/').flush({ nombre: ['Ya existe un proyecto con este nombre.'] }, { status: 400, statusText: 'Bad Request' });
    expect(component.error).toContain('Ya existe');
    expect(component.showForm).toBe(true);
    expect(navigate).not.toHaveBeenCalled();
  });
});
