# prover/server

This package contains the web server, the application window, and the management of the run processes.

```mermaid
flowchart TD
    W[window.py] --> A[app.py]
    A --> R[runs.py<br/>routes of the runs]
    A --> S[settings.py<br/>routes of Setup]
    R --> B[submission.py]
    S --> B
    R --> L[lifecycle.py]
    S --> L & P[processes.py] & E[releases.py]
    L -->|starts a process per run| X[stages/run.py]
```

| Module | Contents |
| --- | --- |
| `app.py` | The application: its pages, its middleware, and the routes of the other modules |
| `runs.py` | The routes that submit, show, stop, resume, and delete runs |
| `settings.py` | The routes of the models, releases, libraries, accounts, and processes |
| `submission.py` | The requests that the routes accept, and their validation |
| `lifecycle.py` | The state of a run on disk, and the start and the end of its process |
| `processes.py` | The list of the processes of the application |
| `releases.py` | The installation of Lean releases |
| `window.py` | The native window, in whose process the server runs |

A new route belongs in the module of its resource, and a new resource receives a module of its own with a router that `app.py` includes. The page of the runs shows text written by models, and the content policy that `app.py` sends with it therefore admits only scripts of the server itself and lets the styles of a formula load nothing from elsewhere; the libraries of the pages come from `node_modules` under `/vendor`. The import of the package sets the variables of `.env`, since some modules read them when they are imported.

A process of a run is recognized by its command line, `stages/run.py` followed by the folder of the run, and no process id is stored. A change of this path makes a running run appear interrupted.
