import { Component, OnInit, ChangeDetectorRef } from '@angular/core';
import { CommonModule, formatDate } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ApiService, User, Proyecto, ProyectoCheckResumen } from '../../services/api.service';
import { forkJoin } from 'rxjs';
import { Router } from '@angular/router';
import { planningIssues, planningLabel, planningPace, queueOutOfOrder } from '../../shared/project-planning';
import { ordenarPorEdificio } from '../../shared/edificios';
import { EditorEdificioComponent } from '../../shared/editor-edificio.component';

/** Una casilla de la lista de control en la fila del proyecto. */
interface CasillaCheck {
  completado: boolean;
  /** Pendiente con su fecha ya pasada. */
  vencido: boolean;
  texto: string;
}

interface ProjectGroup {
  username: string;
  userUrl: string;
  /** Todos (el ritmo de la ferralla se calcula con todos). */
  projects: Proyecto[];
  /** Los que se ven con los filtros. */
  visibles: Proyecto[];
  /** Proyectos archivados de todas las ferrallas, al final de la lista. */
  archived?: boolean;
}

/** Para filtrar la lista: cada proyecto esta en una sola. */
export type CategoriaProyecto = 'estudio' | 'por_empezar' | 'fabricando' | 'fabricado';

export const CATEGORIAS: ReadonlyArray<{ clave: CategoriaProyecto; texto: string }> = [
  { clave: 'estudio', texto: 'En estudio' },
  { clave: 'por_empezar', texto: 'Por empezar' },
  { clave: 'fabricando', texto: 'En fabricación' },
  { clave: 'fabricado', texto: 'Fabricados' },
];

/** En estudio (fantasma); fabricado (todos sus modulos, previstos incluidos, o archivado);
 *  en fabricacion (alguno hecho); si no, por empezar. */
export function categoriaDe(project: Proyecto): CategoriaProyecto {
  if (project.archivado_at) return 'fabricado';
  if (project.fantasma) return 'estudio';
  const total = project.modulos_count || 0;
  const hechos = project.modulos_completados || 0;
  const terminado = project.planificacion ? project.planificacion.estado === 'COMPLETADO' : total > 0 && hechos >= total;
  if (terminado) return 'fabricado';
  return hechos > 0 ? 'fabricando' : 'por_empezar';
}

// Lo que se oculta se recuerda en este navegador (si deja).
const CLAVE_OCULTAS = 'admin-proyectos-ocultos';

function leerOcultas(): Set<CategoriaProyecto> {
  try {
    const guardadas = JSON.parse(localStorage.getItem(CLAVE_OCULTAS) || '[]');
    const validas = new Set(CATEGORIAS.map(c => c.clave));
    return new Set(Array.isArray(guardadas) ? guardadas.filter((c): c is CategoriaProyecto => validas.has(c)) : []);
  } catch {
    return new Set();
  }
}

function guardarOcultas(ocultas: Set<CategoriaProyecto>): void {
  try {
    localStorage.setItem(CLAVE_OCULTAS, JSON.stringify([...ocultas]));
  } catch {
    // Sin almacenamiento: vale hasta recargar.
  }
}

/**
 * Listado de proyectos por ferralla y alta de proyecto.
 *
 * Un proyecto nace solo con nombre (y ferralla si se conoce): sirve para
 * gestionar fechas y validaciones previas antes de tener datos. Todo lo demas
 * (modulos, plano, documentos, plazo, limites) se completa desde su detalle,
 * al que se salta nada mas crearlo.
 */
@Component({
  selector: 'app-proyectos',
  standalone: true,
  imports: [CommonModule, EditorEdificioComponent, FormsModule],
  templateUrl: './proyectos.component.html',
  styleUrls: ['../admin-theme.css', './proyectos.component.css']
})
export class ProyectosComponent implements OnInit {
  readonly planningPace = planningPace;
  readonly queueOutOfOrder = queueOutOfOrder;
  readonly planningIssues = planningIssues;
  readonly planningLabel = planningLabel;
  readonly categorias = CATEGORIAS;
  readonly categoriaDe = categoriaDe;
  /** Lo que no se ve en la lista. */
  ocultas = leerOcultas();
  /** Cuantos hay de cada (sin filtrar). */
  cuentas: Record<CategoriaProyecto, number> = { estudio: 0, por_empezar: 0, fabricando: 0, fabricado: 0 };
  users: User[] = [];
  projects: Proyecto[] = [];
  groupedProjects: ProjectGroup[] = [];
  /** Casillas de la lista de control de cada proyecto, alineadas con la lista maestra
   *  (null donde el proyecto no tiene ese paso). */
  casillas = new Map<number, Array<CasillaCheck | null>>();
  loading = false;
  error = '';
  showForm = false;
  newProject: { nombre: string; usuario: string | null; fantasma: boolean } = { nombre: '', usuario: null, fantasma: false };

  /** El edificio abierto en el editor: undefined, ninguno; null, uno nuevo. */
  edificioEnEditor: number | null | undefined = undefined;

  constructor(private api: ApiService, private router: Router, private cdr: ChangeDetectorRef) { }

  ngOnInit(): void {
    this.loadData();
  }

  /** Las ferrallas para un edificio nuevo. */
  get ferrallasOpciones(): Array<{ id: number; nombre: string }> {
    return this.users.map(user => ({ id: user.id, nombre: user.first_name || user.username }));
  }

  editarEdificio(id: number | null): void {
    this.edificioEnEditor = id;
  }

  /** Al cerrar el editor: si se guardo o se borro, la lista de nuevo. */
  cerrarEditor(cambio: boolean): void {
    this.edificioEnEditor = undefined;
    if (cambio) this.loadData();
    this.cdr.detectChanges();
  }

  loadData() {
    this.loading = true;
    forkJoin({
      users: this.api.getUsers(),
      projects: this.api.getProyectos()
    }).subscribe({
      next: (data) => {
        this.users = data.users;
        this.projects = data.projects;
        this.groupProjects();
        this.loading = false;
        this.cdr.detectChanges();
      },
      error: (err) => {
        console.error('Error loading data', err);
        this.error = 'Error cargando datos';
        this.loading = false;
        this.cdr.detectChanges();
      }
    });
  }

  groupProjects() {
    const groups: { [key: string]: ProjectGroup } = {};

    // Initialize groups for all users
    this.users.forEach(user => {
      groups[user.url] = {
        username: user.first_name || user.username,
        userUrl: user.url,
        projects: [],
        visibles: [],
      };
    });

    // Add "Sin Asignar" group
    groups['__unassigned__'] = {
      username: 'Sin ferralla',
      userUrl: '',
      projects: [],
      visibles: [],
    };

    // Distribute projects (los archivados van aparte, al final)
    const archived = this.projects.filter(project => project.archivado_at);
    this.projects.filter(project => !project.archivado_at).forEach(project => {
      if (project.usuario && groups[project.usuario]) {
        groups[project.usuario].projects.push(project);
      } else {
        groups['__unassigned__'].projects.push(project);
      }
    });

    // Solo ferrallas con proyectos; los sin ferralla van primero.
    const unassigned = groups['__unassigned__'];
    delete groups['__unassigned__'];

    // Dentro de cada ferralla, por edificio y de abajo arriba.
    Object.values(groups).forEach(group => group.projects = ordenarPorEdificio(group.projects));
    const todos = Object.values(groups).filter(group => group.projects.length > 0);
    if (unassigned.projects.length > 0) {
      todos.unshift(unassigned);
    }
    if (archived.length > 0) {
      todos.push({ username: 'Archivados', userUrl: '__archived__', projects: archived, visibles: [], archived: true });
    }
    // Solo las ferrallas con algo que se vea.
    this.cuentas = { estudio: 0, por_empezar: 0, fabricando: 0, fabricado: 0 };
    for (const project of this.projects) this.cuentas[categoriaDe(project)]++;
    todos.forEach(group => group.visibles = group.projects.filter(project => !this.ocultas.has(categoriaDe(project))));
    this.groupedProjects = todos.filter(group => group.visibles.length > 0);
    this.calcularCasillas();
  }

  /** Ensenar u ocultar los de una categoria. */
  alternarCategoria(clave: CategoriaProyecto): void {
    if (this.ocultas.has(clave)) this.ocultas.delete(clave);
    else this.ocultas.add(clave);
    this.ocultas = new Set(this.ocultas);
    guardarOcultas(this.ocultas);
    this.groupProjects();
  }

  /** "12 proyectos"; con filtros, "3 de 12 proyectos". */
  cuentaGrupo(group: ProjectGroup): string {
    const total = group.projects.length;
    const vistos = group.visibles.length;
    const palabra = total === 1 ? 'proyecto' : 'proyectos';
    return vistos === total ? `${total} ${palabra}` : `${vistos} de ${total} ${palabra}`;
  }

  /** Una columna por paso de la lista maestra, en su orden, igual en todas las filas;
   *  los pasos propios de cada proyecto, al final. */
  private calcularCasillas(): void {
    const orden = new Map<number, number>();
    for (const project of this.projects) {
      for (const check of project.checks_resumen || []) {
        if (check.definicion !== null && !orden.has(check.definicion)) orden.set(check.definicion, check.orden);
      }
    }
    const columnas = [...orden.entries()].sort((a, b) => a[1] - b[1] || a[0] - b[0]).map(([definicion]) => definicion);
    const hoy = formatDate(new Date(), 'yyyy-MM-dd', 'en-US');
    this.casillas = new Map();
    for (const project of this.projects) {
      const checks = project.checks_resumen || [];
      if (!checks.length) continue;
      const porDefinicion = new Map(checks.filter(c => c.definicion !== null).map(c => [c.definicion, c]));
      const propios = checks.filter(c => c.definicion === null || !orden.has(c.definicion));
      this.casillas.set(project.id, [
        ...columnas.map(definicion => porDefinicion.get(definicion) ?? null),
        ...propios,
      ].map(check => check ? this.casilla(check, hoy) : null));
    }
  }

  private casilla(check: ProyectoCheckResumen, hoy: string): CasillaCheck {
    const fecha = (iso: string) => iso.slice(0, 10).split('-').reverse().join('/');
    const vencido = !check.completado && !!check.fecha_limite && check.fecha_limite < hoy;
    const texto = check.completado
      ? `${check.titulo} · hecho${check.completado_at ? ' el ' + formatDate(check.completado_at, 'dd/MM/yyyy', 'en-US') : ''}`
      : check.fecha_limite
        ? `${check.titulo} · ${vencido ? 'vencido el' : 'antes del'} ${fecha(check.fecha_limite)}`
        : `${check.titulo} · pendiente`;
    return { completado: check.completado, vencido, texto };
  }

  /** Cabecera antes del primer forjado de cada edificio que se ve (si la ferralla tiene edificios). */
  edificioCabecera(group: ProjectGroup, index: number): string | null {
    if (group.archived || !group.projects.some(project => project.edificio)) return null;
    const project = group.visibles[index];
    const anterior = group.visibles[index - 1];
    if (anterior && (anterior.edificio ?? null) === (project.edificio ?? null)) return null;
    if (!project.edificio) return 'Sin edificio';
    const forjados = group.projects.filter(other => other.edificio === project.edificio).length;
    return `${project.edificio_nombre} · ${forjados} ${forjados === 1 ? 'forjado' : 'forjados'}`;
  }

  /** Un fantasma se simula sobre una ferralla: hasta elegirla no se crea. */
  get faltaFerralla(): boolean {
    return this.newProject.fantasma && !this.newProject.usuario;
  }

  toggleForm() {
    this.showForm = !this.showForm;
    this.error = '';
    this.newProject = { nombre: '', usuario: null, fantasma: false };
    this.cdr.detectChanges();
  }

  createProyecto() {
    const nombre = this.newProject.nombre.trim();
    if (!nombre || this.loading || this.faltaFerralla) return;
    this.error = '';
    this.loading = true;
    const usuario = this.newProject.usuario || null;
    this.api.createProyecto({ nombre, usuario, fantasma: this.newProject.fantasma }).subscribe({
      next: (project) => {
        this.loading = false;
        this.manageProject(project);
      },
      error: (err) => {
        console.error('Error creating project', err);
        this.error = this.apiErrorMessage(err, 'Error creando el proyecto.');
        this.loading = false;
        this.cdr.detectChanges();
      }
    });
  }

  private apiErrorMessage(err: any, fallback: string): string {
    const payload = err?.error;
    if (typeof payload === 'string' && payload.trim()) return payload;
    if (payload?.message) return payload.message;
    if (payload?.detail) return payload.detail;
    if (payload && typeof payload === 'object') {
      const fieldErrors = Object.entries(payload)
        .flatMap(([key, value]) => {
          const messages = Array.isArray(value) ? value : [value];
          return messages.map(message => `${key}: ${message}`);
        });
      if (fieldErrors.length) return fieldErrors.join(' ');
    }
    return fallback;
  }

  manageProject(project: Proyecto) {
    this.router.navigate(['/admin-dashboard/proyectos', project.id]);
  }

  onProjectRowKeydown(event: KeyboardEvent, project: Proyecto): void {
    if (event.target !== event.currentTarget) {
      return;
    }
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      this.manageProject(project);
    }
  }

  confirmDelete(project: Proyecto) {
    if (confirm(`¿Eliminar proyecto ${project.nombre}?`)) {
      this.deleteProyecto(project.id);
    }
  }

  deleteProyecto(id: number) {
    this.loading = true;
    this.api.deleteProyecto(id).subscribe({
      next: () => {
        this.projects = this.projects.filter(p => p.id !== id);
        this.groupProjects();
        this.loading = false;
        this.cdr.detectChanges();
      },
      error: (err) => {
        console.error('Error deleting project', err);
        this.error = 'Error eliminando proyecto';
        this.loading = false;
      }
    });
  }
}
