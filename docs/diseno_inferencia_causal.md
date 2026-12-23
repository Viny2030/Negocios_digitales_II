# Diseño: inferencia causal con grafos

Estado al 23/12/2026: **etapas 1 a 3 hechas** (estimador, simulador, panel
semanal y pestaña "Causalidad"). Falta la 4: los resultados. Este archivo no incluye datos de canales de
YouTube: los números de la sección 5 salen de datos simulados.

## 1. Preguntas

| | Pregunta | ¿Se puede responder? |
|---|---|---|
| P1 | Si un canal publica más una semana, ¿crecen más sus vistas la semana siguiente? | Sí, con los supuestos de la sección 3 |
| P2 | Si a un canal le crecen las vistas, ¿publica más la semana siguiente? | Sí, con el mismo panel y los mismos cuidados |
| P3 | ¿Cuánto cambió las vistas la nueva forma de contarlas de YouTube, de noviembre de 2026? | **No como efecto causal.** Alcanzó a todos los canales a la vez, no hay grupo de comparación y casi no hay fotos anteriores. Se trata como un quiebre: los datos previos no entran en P1 ni en P2 |

P1 es la pregunta principal. P2 se informa siempre al lado, porque es la explicación rival.

## 2. Qué se mide

La unidad es **canal por semana**. No se usa el día: las estadísticas de YouTube a veces llegan sin actualizar
y al día siguiente saltan. Pasó el 07/12/2026.

| Símbolo | Variable | Cómo se calcula |
|---|---|---|
| A | Publicaciones de la semana | `log(1 + diferencia de total_posts)` |
| G | Crecimiento de vistas | `100 × diferencia de log(total_views)`, en puntos |
| S | Suscriptores | `log(followers)`; YouTube los redondea, por eso no es el resultado principal |
| U | Lo propio del canal que no cambia (calidad, equipo, idioma) | No se observa: se elimina comparando al canal consigo mismo |
| C | Lo que le pasa a toda una categoría esa semana | Se elimina comparando con canales de la misma categoría y semana |
| E | Hechos propios del canal en esa semana (un viral, una noticia) | **No se observa ni se puede eliminar** |

## 3. Grafo causal

Cada flecha es un supuesto: "esto puede causar aquello". Una flecha que falta es un supuesto más fuerte.

```mermaid
flowchart LR
    U["U · Lo propio del canal<br/>no observado, fijo"]
    C["C · Semana de la categoría"]
    E["E · Hecho propio de la semana<br/>no observado"]
    A0["A · Publicaciones<br/>semana anterior"]
    G0["G · Crecimiento de vistas<br/>semana anterior"]
    A1["A · Publicaciones<br/>esta semana"]
    G1["G · Crecimiento de vistas<br/>esta semana"]
    G2["G · Crecimiento de vistas<br/>semana siguiente"]
    A0 --> A1
    A0 --> G1
    G0 --> A1
    G0 --> G1
    A1 ==> G1
    A1 ==> G2
    G1 ==> G2
    C --> A1
    C --> G1
    U --> A1
    U --> G1
    U --> G2
    E -.-> A1
    E -.-> G1
    E -.-> G2
    classDef efecto fill:#dbeafe,stroke:#1d4ed8,color:#0f172a
    classDef oculto fill:#fef3c7,stroke:#b45309,color:#0f172a
    class A1,G1,G2 efecto
    class U,E oculto
```

Las flechas gruesas son el efecto que se busca. Las punteadas son la amenaza que el método no resuelve. Para
que se lea, el dibujo omite la semana de categoría siguiente y los suscriptores; el control sí los incluyó.

**Qué hay que ajustar.** Se comprobó sobre el grafo de cuatro semanas (criterio de la puerta trasera):

| Se ajusta por | ¿Aísla el efecto? |
|---|---|
| Nada (correlación simple) | No |
| Canal | No |
| Canal y categoría-semana | No |
| Lo anterior y vistas previas | No |
| **Canal, categoría-semana, vistas previas y publicaciones previas** | **Sí** |
| Lo anterior y vistas de *esta* semana | No: son parte del camino del efecto |
| Conjunto correcto, si existe E | No |

Para P2 hay que agregar las publicaciones de *esta* semana: influyen en las vistas de esta semana y en lo que se
publica en la siguiente.

**Supuestos que quedan escritos en cada resultado:**
1. No hay un hecho propio de la semana (E) que mueva a la vez publicaciones y vistas. Es el más débil.
2. Lo que un canal publica no cambia las vistas de los otros canales del panel.
3. El efecto es parecido entre canales; se revisa separando por tamaño y categoría.
4. La diferencia de `total_posts` representa lo publicado. Borrar o volver privados videos la distorsiona.

## 4. Estimación

```mermaid
flowchart TD
    F["Fotos diarias"] --> W["Panel canal por semana"]
    W --> V{"¿Hay 12 semanas<br/>y pasa los controles?"}
    V -- "No" --> X["No se muestra ningún efecto<br/>se informa qué falta"]
    V -- "Sí" --> M["Modelo con canal, categoría-semana<br/>y semana previa"]
    M --> B["Margen de error<br/>agrupado por canal"]
    B --> R["Pruebas de refutación"]
    R --> I["Informe: efecto, margen,<br/>supuestos y sensibilidad"]
```

- **Modelo de P1:** G de la semana siguiente según A de esta semana, controlando G y A de la semana previa.
- **Modelo de P2:** A de la semana siguiente según G de esta semana, controlando A de esta semana, y G y A de la
  previa.
- **Lo propio del canal** se elimina restando a cada semana el promedio de las *posteriores*, con la distancia al
  promedio de las *anteriores* como instrumento. El efecto fijo común sesga el resultado cuando hay pocas
  semanas; esta forma no. **Categoría y semana** se descuentan con un efecto por cada combinación.
- **Margen de error** agrupado por canal, porque las semanas de un mismo canal no son independientes.
- **No informa nada** con menos de 12 semanas o de 100 canales.
- **Semanas:** de lunes a domingo, entre la foto de un domingo y la del siguiente. Si falta una, se usa la del día
  de al lado y el cambio se lleva a siete días. Los días en que más de la mitad de los canales repite sus vistas se
  tratan como días sin foto. El panel empieza el 30/11/2026, después del cambio de conteo.
- **Exclusiones, fijadas antes de mirar el resultado:** semanas sin foto en ambos extremos, canales con menos de
  1.000 vistas, semanas en las que baja `total_posts` o `total_views`. El crecimiento se recorta al 1 % y 99 %.
- **Canales nuevos:** los que entraron con el panel ya empezado se comparan solo entre ellos, porque la búsqueda
  automática elige canales ya populares. Los canales dados de baja se conservan.
- Código: `app/services/weekly_panel.py` y `app/services/causal_panel.py`. Para ver cuántas semanas útiles hay:
  `python -m scripts.estado_panel_causal`.

## 5. Prueba con datos simulados

Se fabricaron paneles donde el efecto verdadero se conoce, con variación parecida a la de un panel real. La tabla
sale de `python -m scripts.validar_causal` (200 paneles por fila, menos de un minuto):

| Pregunta | Canales | Semanas | Efecto real | Resultado medio | El margen contiene la verdad (ideal 95 %) | Menor efecto detectable |
|---|---|---|---|---|---|---|
| P1 | 800 | 12 | 0,161 | 0,158 | 98 % | 0,095 |
| P1 | 800 | 26 | 0,161 | 0,161 | 95 % | 0,048 |
| P1 | 2.000 | 12 | 0,161 | 0,161 | 96 % | 0,064 |
| P1 | 2.000 | 26 | 0,161 | 0,161 | 96 % | 0,031 |
| P1 | 2.000 | 12 | 0 | 0,000 | 96 % | 0,063 |
| P1 | 2.000 | 26 | 0 | 0,000 | 96 % | 0,031 |
| P2 | 2.000 | 12 | 0,100 | 0,099 | 98 % | 0,024 |
| P2 | 2.000 | 12 | 0 | -0,001 | 98 % | 0,023 |

En los mismos paneles, la correlación simple da cerca de 0,88 cuando el efecto es 0,161, y cerca de 0,59 cuando
es cero.

**Por qué este método y no el primero que se probó.** El efecto fijo con corrección por mitades detectaba efectos
más chicos (0,041 con 2.000 canales y 12 semanas), pero su margen contenía la verdad el 90 % de las veces. Se
eligió el que no promete más precisión de la que tiene.

**¿Qué pasa si existe E?** P1, efecto verdadero cero, 2.000 canales, 26 semanas:

| Fuerza del hecho oculto | Efecto falso que aparece | El margen contiene la verdad |
|---|---|---|
| 0,2 (débil) | 0,024 | 36 % |
| 0,5 (medio) | 0,125 | 0 % |

**Más datos no arreglan esto.** Un hecho oculto de fuerza media inventa un efecto casi tan grande como el
verdadero de la primera tabla. Por eso ningún resultado se presenta como demostrado.

## 6. Pruebas antes de informar un resultado

1. **Tratamiento falso:** repartir las publicaciones al azar entre canales de la misma categoría y semana. El
   efecto tiene que desaparecer.
2. **Estabilidad:** repetir por mitades de canales, por tamaño y sin las categorías más grandes.
3. **Sensibilidad:** informar qué fuerza tendría que tener E para anular el resultado.
4. **Dirección:** mostrar P2 junto a P1.

No se usa la prueba de "publicaciones futuras": el grafo admite que las vistas cambien lo que se publica
después, y esa prueba daría falsas alarmas.

**Cómo se redacta:** "bajo estos supuestos, los datos son compatibles con un efecto de X (entre Y y Z)". Nunca
"publicar más hace crecer".

## 7. Datos y fechas

| Hito | Fecha |
|---|---|
| Primera semana del panel (unos 800 canales) | 30/11/2026 |
| Se llega a 12 semanas, solo con los 800 canales iniciales | 21/02/2027 |
| Primera semana completa con 2.000 canales | 14/12/2026 |
| 12 semanas con 2.000 canales: primer resultado, exploratorio | 07/03/2027 |
| 26 semanas: resultado principal | 13/06/2027 |

**Depende de la autorización de YouTube.** Sin ella no se pueden guardar más de 30 días ni calcular métricas
propias (ver [politicas_youtube.md](politicas_youtube.md)), y cuatro semanas no alcanzan para este método.
Los resultados por canal no se publican.

## 8. Etapas

1. **Hecha.** Simulador y estimador, con tests que exigen recuperar un efecto conocido y no inventar uno nulo.
2. **Hecha.** Panel semanal y controles de calidad.
3. **Hecha.** Pestaña "Causalidad", con acceso solo para el equipo: grafo, supuestos y avance de semanas. **No muestra
   ningún efecto antes de las 12 semanas.** Grafos y guía en español e inglés.
4. Resultado exploratorio en marzo y principal en junio de 2027.
