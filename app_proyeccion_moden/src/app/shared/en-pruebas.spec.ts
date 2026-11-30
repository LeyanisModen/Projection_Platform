import { describe, expect, it } from 'vitest';

import { enPruebas, nombreDescarga } from './en-pruebas';

describe('Lo que aun no va a produccion', () => {
  it('solo se ve en staging y en local', () => {
    expect(enPruebas('calm-curiosity-staging.up.railway.app')).toBe(true);
    expect(enPruebas('localhost')).toBe(true);
    expect(enPruebas('127.0.0.1')).toBe(true);
    expect(enPruebas('calm-curiosity-production.up.railway.app')).toBe(false);
    expect(enPruebas('app.moden.es')).toBe(false);
  });

  it('descarga con el nombre que manda el servidor', () => {
    expect(nombreDescarga('attachment; filename="Etiquetas_ARKAIATE_P03.pdf"', 'x.pdf')).toBe('Etiquetas_ARKAIATE_P03.pdf');
    expect(nombreDescarga("attachment; filename*=UTF-8''etiquetas%20se%C3%B1a.prn", 'x.pdf')).toBe('etiquetas seña.prn');
    expect(nombreDescarga(null, 'Etiquetas P1.pdf')).toBe('Etiquetas P1.pdf');
  });
});
