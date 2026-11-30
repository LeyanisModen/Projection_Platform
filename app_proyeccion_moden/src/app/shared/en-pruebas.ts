/**
 * Lo que aun no va a produccion se ve solo en staging y en local. El mismo
 * build sirve a los dos entornos, asi que se decide por el dominio. Hoy: los
 * botones de etiquetas y resumen de kilos de la tarjeta del proyecto y su
 * subida en el admin.
 */
export function enPruebas(hostname: string = globalThis.location?.hostname ?? ''): boolean {
  return /staging|localhost|127\.0\.0\.1/i.test(hostname);
}

/** El nombre del fichero que manda el servidor (Content-Disposition) o ``porDefecto``. */
export function nombreDescarga(cabecera: string | null, porDefecto: string): string {
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(cabecera ?? '');
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1].trim());
    } catch {
      // Mal codificado: el otro.
    }
  }
  const simple = /filename="?([^";]+)"?/i.exec(cabecera ?? '');
  return simple ? simple[1].trim() : porDefecto;
}
