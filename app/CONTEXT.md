# app

`launch` starts the application window (`prover/server/window.py`), whose server runs in the same process, and writes its output to `server.log` in the folder of the runs. The entry in the application menu that `install` creates calls this script. Since such an entry loads no shell profile, the script sets the path of the required programs itself.

The window, the server, and the runs are related as follows.

```mermaid
flowchart LR
    M[Application menu] --> L[app/launch]
    L --> W[prover/server/window.py]
    subgraph One process
        W --> S[prover/server/app.py]
    end
    S -->|starts| R[Runs, each a process<br/>that outlives the window]
    L -->|output| G[server.log]
```

A second start raises the open window. Closing the window ends the server, whereas the runs continue in their own processes.
