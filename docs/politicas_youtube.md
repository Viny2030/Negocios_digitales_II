# Políticas de la API de YouTube: situación y solicitud a Google

Revisado el 23/12/2026. Fuentes:
[políticas para desarrolladores](https://developers.google.com/youtube/terms/developer-policies),
[política de métricas derivadas](https://developers.google.com/youtube/terms/derived-metrics-policy) y
[formulario](https://support.google.com/youtube/contact/yt_api_form). Este documento es una guía de trabajo,
no asesoramiento legal.

## 1. Qué exige YouTube y qué hace el proyecto

El proyecto lee datos públicos con una clave de API, sin autorización de los dueños de los canales
(«Non-Authorized Data»).

| Regla | Qué hace el proyecto | Estado |
|---|---|---|
| III.E.4: no guardar esas estadísticas más de 30 días | Guarda una foto diaria sin límite de tiempo | Requiere autorización, o retención de 30 días |
| III.E.4: refrescar nombres y títulos cada 30 días como máximo | El nombre y el @ se refrescan en cada foto | Cumple para los canales activos |
| No crear datos o métricas derivadas | Calcula NER, señales de audiencia, proyecciones | Requiere autorización |
| III.E.2: no agregar datos de canales de distintos dueños | Calcula Gini, distribuciones y promedios por categoría | Requiere autorización |

La sección III.L y la política de métricas derivadas prevén una excepción para desarrolladores auditados con
el caso de uso **«Analytics & Reporting»**. Una vez aceptada, permite métricas y puntajes propios,
clasificaciones, y guardar estadísticas y métricas hasta **36 meses**. Las métricas propias tienen que
presentarse como propias, no como datos de YouTube.

El programa para investigadores de YouTube no sirve para vender un producto: exige una institución académica
y uso no comercial.

## 2. Retención de fotos

`SNAPSHOT_RETENTION_DAYS` borra, después de cada foto diaria, las más viejas que esa cantidad de días.
**El borrado no se puede deshacer.** Sin definir (como está ahora) no borra nada.

| Situación | Valor |
|---|---|
| Sin autorización de Google | `30` |
| Con autorización «Analytics & Reporting» | `1095` (36 meses) |

Con 30 días dejan de ser posibles las proyecciones y comparaciones de más de un mes. Cada foto también está
en la base cifrada que GitHub Actions guarda como artefacto: esas copias vencen por separado, según
`retention-days` en el workflow.

**Decisión pendiente:** mantener el historial mientras se tramita la solicitud, o aplicar 30 días desde ya.

## 3. Borrador para el formulario

Lo completa y envía el titular del proyecto de Google Cloud. Los datos personales y el número de proyecto no
van en este repositorio, que es público.

- **Caso de uso:** Analytics & Reporting.
- **Qué hace la aplicación:** sigue unos 2.000 canales públicos de YouTube y muestra su evolución, su
  interacción y comparaciones por categoría.
- **Datos que usa:** `channels.list` (nombre, @, país, suscriptores, vistas, videos), `playlistItems.list`
  (últimos videos), `videos.list` (vistas, me gusta y comentarios de esos videos; canales en tendencias) y
  `search.list` (búsqueda por tema). No usa datos de espectadores ni datos autorizados por los dueños.
- **Qué guarda:** una foto diaria por canal con suscriptores, vistas, cantidad de videos e interacción. No
  guarda títulos de videos ni comentarios.
- **Métricas propias:** NER ((me gusta + comentarios) / vistas de los últimos videos), concentración (Gini),
  proyecciones de tendencia y señales de audiencia para revisar.
- **Conservación pedida:** 36 meses.
- **Consumo diario:** unas 2.440 unidades para la foto, con la cuota estándar de 10.000.

Antes de enviarlo, tener listo:

- [ ] La URL donde se pueda ver la aplicación, o capturas si todavía no está publicada.
- [ ] Política de privacidad y términos de uso publicados, que mencionen el uso de la API de YouTube y
      enlacen sus términos y la política de privacidad de Google.
- [ ] Quién la usa y si se cobra.
- [ ] Revisión de los nombres de las señales de audiencia: son indicios, no una prueba de fraude.
