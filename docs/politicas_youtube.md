# Políticas de la API de YouTube y solicitud al programa de investigadores

Revisado el 23/12/2026. Fuentes:
[programa de investigadores](https://research.youtube/how-it-works/),
[sus términos](https://research.youtube/policies/terms/) y
[políticas para desarrolladores](https://developers.google.com/youtube/terms/developer-policies).
Este documento es una guía de trabajo, no asesoramiento legal.

El proyecto es una **investigación universitaria sin fines comerciales**. Por eso la vía elegida es el
**YouTube Researcher Program**, disponible en la Argentina. La solicitud todavía no se presentó.

## 1. Qué exige YouTube y cómo queda el proyecto

| Tema | Sin autorización | Con el programa |
|---|---|---|
| Métricas propias (NER, Gini, señales de audiencia) | No permitidas | Se pueden crear y publicar en la investigación (5.a) |
| Mostrar datos de canales a terceros | Según las políticas generales | No permitido (7.a) |
| Usar los datos en una aplicación propia | Según las políticas generales | Solo para uso personal en la investigación (7.b) |
| Venta | No aplica | El proyecto no puede estar destinado a la venta (4.c) |
| Conservar datos | Estadísticas: 30 días como máximo | Refrescar cada 30 días, hasta fijarlos para cerrar el análisis (7.c) |
| Publicar resultados | No aplica | Avisar unos 7 días antes, enviar copia y preferir acceso abierto (6.a, 6.b, 6.d) |

En consecuencia:

- **El sitio desplegado es privado.** En producción pide sesión (`REQUIRE_LOGIN`) y el registro está cerrado
  (`OPEN_REGISTRATION`): las cuentas las crea el administrador con su token.
- **Se publican resultados, no el panel ni la base.** La base diaria se guarda cifrada en GitHub Actions.
- **No se ofrece como producto.** Una versión comercial necesitaría otra autorización,
  [«Analytics & Reporting»](https://developers.google.com/youtube/terms/derived-metrics-policy).

## 2. Requisitos para presentarse

- [ ] Ser estudiante, docente o investigador de una universidad acreditada y sin fines de lucro.
- [ ] Aplicar con el correo institucional.
- [ ] Tener experiencia demostrable en el tema y en análisis de datos.
- [ ] No tener relación con Alphabet, Google o YouTube.
- [ ] Declarar conflictos de interés y terceros con interés en la investigación, si los hay.
- [ ] Tener creado el proyecto de Google Cloud.

## 3. Borrador de la solicitud

La completa y envía el investigador responsable. Los datos personales, la universidad y el número de proyecto
de Google Cloud no van en este repositorio, que es público.

**Tema.** Concentración de audiencia e integridad de las métricas públicas en canales de YouTube, por
categoría y país.

**Preguntas**
1. ¿Qué tan concentrada está la audiencia en cada categoría, y cómo cambia en el tiempo?
2. ¿Qué relación hay entre el tamaño de un canal y la interacción que recibe?
3. ¿Qué patrones públicos son compatibles con audiencia inflada, y qué límites tiene detectarlos sin datos
   internos del canal?
4. Si un canal publica más, ¿crecen más sus vistas la semana siguiente, o publica más porque ya venía creciendo?
   (Diseño: [diseno_inferencia_causal.md](diseno_inferencia_causal.md); necesita al menos 12 semanas de datos.)

**Método.** Seguimiento diario de unos 2.000 canales públicos: suscriptores, vistas y cantidad de videos, más
la interacción de sus últimos videos. Estadística descriptiva, índices de desigualdad, correlaciones e inferencia causal
con datos de panel (pregunta 4).

**Limitaciones declaradas.** Los canales salen de las tendencias de YouTube, así que no representan a toda la
plataforma. Los suscriptores vienen redondeados. Las señales de audiencia son indicios, no prueba de fraude.

**Datos.** `channels.list`, `playlistItems.list`, `videos.list` y `search.list`. Sin datos de espectadores, sin
comentarios y sin datos privados de los canales.

**Métricas derivadas.** NER ((me gusta + comentarios) / vistas de los últimos videos), Gini, exponente de
Pareto, participación del 10% mayor, tendencias y puntaje de señales de audiencia.

**Cuota.** Alcanza con la estándar: unas 2.440 unidades por día de las 10.000.

**Resultados.** Publicación académica, en lo posible de acceso abierto.

**Consultas para incluir en la solicitud**
1. ¿Se puede conservar una serie diaria de suscriptores, vistas y cantidad de videos durante todo el estudio?
   Las preguntas 1, 2 y 4 la necesitan, y los términos piden refrescar los datos cada 30 días.
2. ¿Puede acceder al panel privado el resto del equipo de investigación?

## 4. Retención de fotos

`SNAPSHOT_RETENTION_DAYS` borra, después de cada foto diaria, las que tengan más de esa cantidad de días.
**El borrado no se puede deshacer.** Sin definir, como está ahora, no borra nada.

Hasta tener respuesta, conservar más de 30 días queda fuera de las políticas generales. **Decisión pendiente**
del investigador responsable: aplicar `30` desde ya, o conservar la serie mientras se tramita. Las copias
cifradas de GitHub Actions vencen aparte, a los 90 días.
