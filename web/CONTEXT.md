# web

This folder contains the pages of the application, written in plain HTML, CSS, and JavaScript without a build step. `prover/server/app.py` serves the pages at `/`, `/runs`, and `/guide`, the folder itself under `/static`, and the libraries that npm installs (marked, KaTeX, and DOMPurify) under `/vendor`.

The pages load the scripts as follows, and the scripts reach the server only through its routes under `/api`.

```mermaid
flowchart LR
    LA[landing.html] --> SE[setup.js]
    IX[index.html] --> SE
    GU[guide.html] --> SE
    IX --> AP[app.js]
    LA & IX & GU --> AC[activity.js]
    SE -->|event setup, helpers| AP
    SE & AP & AC -->|/api| SV[prover/server/app.py]
```

| File | Contents |
| --- | --- |
| `landing.html`, `index.html`, `guide.html` | The landing page, the page of the runs, and the user guide |
| `app.js` | The form of a new run, the list of runs, and the page of one run |
| `setup.js` | The Setup dialog and the gear that opens it, with the helpers that `app.js` and `activity.js` share |
| `activity.js`, `activity.css` | The panel of the app's processes |
| `theme.js`, `palette.css` | The color theme and its colors |
| `app.css` | The styles of all pages |
| `fonts/`, `guide/` | The bundled fonts with their licenses, and the images of the guide and the README in a white and a dark version |

`architecture-white.webp` and `architecture-dark.webp` show the diagram of `landing.html` and follow its changes. Setup and the activity panel add themselves to every page, and Setup reports a change by the event `setup`, to which the page of the runs listens. `setup.js` must be loaded before `app.js` and `activity.js`, which use its helpers.

Text from a run or a model is untrusted. It is therefore escaped by `esc` or sanitized by DOMPurify before it enters a page. In addition, the content policy of `/runs` admits only scripts from the server itself, so that the page works offline and contains no inline script. Colors come from the variables of `palette.css`, so that every element follows the three themes. A change to the appearance of the page of the runs may require new screenshots, which must show no account name.
