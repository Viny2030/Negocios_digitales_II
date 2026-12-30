"""
Genera la página de la pestaña "Causalidad" en español e inglés: app/static/causal.html y causal_en.html.

    python -m scripts.generar_causal

Los grafos en español son los mismos de docs/diseno_inferencia_causal.md (lo controla un test).
"""
from html import escape
from pathlib import Path

from scripts.generar_diagramas import CSS, MERMAID_SRI, MERMAID_URL, SCRIPT, STATIC_DIR

ES_GRAFO = """\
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
    class U,E oculto"""

ES_PASOS = """\
flowchart TD
    F["Fotos diarias"] --> W["Panel canal por semana"]
    W --> V{"¿Hay 12 semanas<br/>y pasa los controles?"}
    V -- "No" --> X["No se muestra ningún efecto<br/>se informa qué falta"]
    V -- "Sí" --> M["Modelo con canal, categoría-semana<br/>y semana previa"]
    M --> B["Margen de error<br/>agrupado por canal"]
    B --> R["Pruebas de refutación"]
    R --> I["Informe: efecto, margen,<br/>supuestos y sensibilidad"]"""

EN_GRAFO = """\
flowchart LR
    U["U · What is specific to the channel<br/>unobserved, fixed"]
    C["C · Category week"]
    E["E · Event specific to the week<br/>unobserved"]
    A0["A · Posts<br/>previous week"]
    G0["G · View growth<br/>previous week"]
    A1["A · Posts<br/>this week"]
    G1["G · View growth<br/>this week"]
    G2["G · View growth<br/>next week"]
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
    classDef effect fill:#dbeafe,stroke:#1d4ed8,color:#0f172a
    classDef hidden fill:#fef3c7,stroke:#b45309,color:#0f172a
    class A1,G1,G2 effect
    class U,E hidden"""

EN_PASOS = """\
flowchart TD
    F["Daily snapshots"] --> W["Channel-by-week panel"]
    W --> V{"Are there 12 weeks<br/>and do checks pass?"}
    V -- "No" --> X["No effect is shown<br/>what is missing is reported"]
    V -- "Yes" --> M["Model with channel, category-week<br/>and previous week"]
    M --> B["Margin of error<br/>clustered by channel"]
    B --> R["Refutation tests"]
    R --> I["Report: effect, margin,<br/>assumptions and sensitivity"]"""

EXTRA_CSS = """
table { border-collapse:collapse; margin:12px 0; font-size:15px; }
th, td { text-align:left; padding:6px 12px; border-bottom:1px solid var(--line); vertical-align:top; }
li { margin:4px 0; }
"""

PAGES = {
    "es": {
        "file": "causal.html",
        "back": ("← Volver al panel", "/dashboard"),
        "other": ("English", "/guia/en/causal"),
        "title": "Inferencia causal: publicaciones y vistas",
        "lead": "Qué se quiere averiguar, qué se supone y cómo se calcula.",
        "stance": (
            "Una correlación dice que dos cosas se mueven juntas, no que una cause la otra. Los resultados valen solo "
            "bajo los supuestos de esta página y no se presentan como demostrados."
        ),
        "questions": "Las dos preguntas",
        "question_items": [
            "Si un canal publica más una semana, ¿crecen más sus vistas la semana siguiente?",
            "Si a un canal le crecen las vistas, ¿publica más la semana siguiente? Se informa siempre junto a la "
            "primera, porque es la explicación rival.",
        ],
        "graph": "El grafo causal",
        "graph_intro": (
            "Cada flecha es un supuesto: esto puede causar aquello. Las gruesas son el efecto que se busca. Las "
            "punteadas son la amenaza que el método no resuelve."
        ),
        "adjust": "Qué se descuenta para aislar el efecto",
        "adjust_head": ("Se descuenta", "Cómo"),
        "adjust_rows": [
            ("Lo propio de cada canal", "El canal se compara consigo mismo"),
            ("Lo que le pasa a toda la categoría esa semana", "Se compara con canales de la misma categoría y semana"),
            ("Lo que ya venía pasando", "Se tienen en cuenta las publicaciones y las vistas de la semana previa"),
            ("Un hecho propio de esa semana (un viral, una noticia)", "No se puede descontar: no lo observamos"),
        ],
        "assume": "Supuestos",
        "assume_items": [
            "No hay un hecho propio de la semana que mueva a la vez publicaciones y vistas. Es el más débil: con datos "
            "simulados, uno de fuerza media inventó un efecto donde no había ninguno.",
            "Lo que un canal publica no cambia las vistas de los otros canales seguidos.",
            "El efecto es parecido entre canales. Se revisa separando por tamaño y categoría.",
            "El cambio en la cantidad de videos representa lo publicado. Borrar videos lo distorsiona, y esas "
            "semanas se descartan.",
        ],
        "steps": "Los pasos del cálculo",
        "steps_intro": "Con menos de 12 semanas útiles no se informa ningún efecto.",
        "read": "Cómo leer un resultado",
        "read_text": (
            "La forma correcta es: «bajo estos supuestos, los datos son compatibles con un efecto de X, entre Y y Z». "
            "No corresponde decir que publicar más hace crecer un canal, ni usarlo para predecir un canal en particular."
        ),
        "offline": "Si no ves los grafos, el navegador no pudo cargar Mermaid y queda a la vista su código fuente.",
        "graphs": (ES_GRAFO, ES_PASOS),
    },
    "en": {
        "file": "causal_en.html",
        "back": ("← Back to the dashboard", "/dashboard"),
        "other": ("Español", "/guia/causal"),
        "title": "Causal inference: posts and views",
        "lead": "What we want to find out, what we assume and how it is calculated.",
        "stance": (
            "A correlation says that two things move together, not that one causes the other. Results hold only under "
            "the assumptions on this page and are not presented as proven."
        ),
        "questions": "The two questions",
        "question_items": [
            "If a channel posts more in one week, do its views grow more the following week?",
            "If a channel's views grow, does it post more the following week? This is always reported next to the "
            "first question, because it is the rival explanation.",
        ],
        "graph": "The causal graph",
        "graph_intro": (
            "Each arrow is an assumption: this can cause that. Thick arrows are the effect we are looking for. Dotted "
            "arrows are the threat that the method does not solve."
        ),
        "adjust": "What is removed to isolate the effect",
        "adjust_head": ("Removed", "How"),
        "adjust_rows": [
            ("What is specific to each channel", "The channel is compared with itself"),
            ("What happens to the whole category that week", "It is compared with channels in the same category and week"),
            ("What was already happening", "Posts and views from the previous week are taken into account"),
            ("An event specific to that week (a viral video, a news story)", "It cannot be removed: we do not observe it"),
        ],
        "assume": "Assumptions",
        "assume_items": [
            "No event specific to the week moves both posts and views. This is the weakest one: with simulated data, "
            "a medium-strength event produced an effect where there was none.",
            "What one channel posts does not change the views of the other tracked channels.",
            "The effect is similar across channels. This is checked by splitting by size and category.",
            "The change in the number of videos represents what was posted. Deleting videos distorts it, and those "
            "weeks are discarded.",
        ],
        "steps": "The calculation steps",
        "steps_intro": "With fewer than 12 usable weeks, no effect is reported.",
        "read": "How to read a result",
        "read_text": (
            "The right wording is: “under these assumptions, the data are compatible with an effect of X, between Y "
            "and Z”. It is not correct to say that posting more makes a channel grow, or to use it to predict a "
            "particular channel."
        ),
        "offline": "If you cannot see the graphs, the browser could not load Mermaid and their source code is shown.",
        "graphs": (EN_GRAFO, EN_PASOS),
    },
}


def render(lang: str) -> str:
    p = PAGES[lang]

    def items(key: str) -> str:
        return "".join(f"<li>{escape(item)}</li>\n" for item in p[key])

    def graph(source: str) -> str:
        return f'<figure><pre class="mermaid">\n{escape(source, quote=False)}\n</pre></figure>\n'

    rows = "".join(f"<tr><td>{escape(a)}</td><td>{escape(b)}</td></tr>\n" for a, b in p["adjust_rows"])
    head = "".join(f"<th>{escape(h)}</th>" for h in p["adjust_head"])
    (back, back_href), (other, other_href) = p["back"], p["other"]
    return (
        f'<!DOCTYPE html>\n<html lang="{lang}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escape(p['title'])}</title>\n<style>{CSS}{EXTRA_CSS}</style>\n</head>\n<body>\n<main>\n"
        f'<nav class="top"><a href="{back_href}">{escape(back)}</a><a href="{other_href}">{escape(other)}</a></nav>\n'
        f'<h1>{escape(p["title"])}</h1>\n<p class="lead">{escape(p["lead"])}</p>\n'
        f'<p class="stance">{escape(p["stance"])}</p>\n'
        f'<h2>{escape(p["questions"])}</h2>\n<ol>\n{items("question_items")}</ol>\n'
        f'<h2>{escape(p["graph"])}</h2>\n<p class="intro">{escape(p["graph_intro"])}</p>\n{graph(p["graphs"][0])}'
        f'<h2>{escape(p["adjust"])}</h2>\n<table>\n<thead><tr>{head}</tr></thead>\n<tbody>\n{rows}</tbody>\n</table>\n'
        f'<h2>{escape(p["assume"])}</h2>\n<ol>\n{items("assume_items")}</ol>\n'
        f'<h2>{escape(p["steps"])}</h2>\n<p class="intro">{escape(p["steps_intro"])}</p>\n{graph(p["graphs"][1])}'
        f'<h2>{escape(p["read"])}</h2>\n<p>{escape(p["read_text"])}</p>\n'
        f'<p class="offline">{escape(p["offline"])}</p>\n</main>\n'
        + SCRIPT.format(url=MERMAID_URL, sri=MERMAID_SRI)
        + "</body>\n</html>\n"
    )


def outputs() -> dict[Path, str]:
    return {STATIC_DIR / page["file"]: render(lang) for lang, page in PAGES.items()}


def main() -> None:
    for path, content in outputs().items():
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"Generado {path.name}")


if __name__ == "__main__":
    main()
