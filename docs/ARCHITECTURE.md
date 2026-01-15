# Proposed Architecture

```mermaid
graph TD
    subgraph "UI Layer (Streamlit for now)"
        A[app.py - Main UI]
    end
    
    subgraph "Orchestration Layer"
        B[SessionOrchestrator]
        C[ProcessManager]
    end
    
    subgraph "Configuration Layer"  
        D[RobotSelector]
        E[SceneBuilder]
        F[beavr-configs]
    end
    
    subgraph "External Processes"
        G[beavr-sim server]
        H[beavr-teleop client]
        I[VR headset/Unity]
    end
    
    A --> B
    B --> C
    B --> D
    B --> E
    D --> F
    E --> F
    C --> G
    C --> H
    H <--> I
    H <--> G
```

## Modularization

```mermaid
graph TD
    App[app.py] --> Styles[styles.py]
    App --> State[state.py]
    App --> Sidebar[sidebar/]
    App --> Views[views/]

    subgraph Sidebar Components
        Sidebar --> TaskConfig[task_config.py]
        Sidebar --> RobotConfig[robot_config.py]
        Sidebar --> RecordingConfig[recording_config.py]
        Sidebar --> OtherConfigs[...]
    end

    subgraph View Components
        Views --> SessionControl[session_control.py]
        Views --> Monitoring[monitoring.py]
        Views --> RecordingView[recording_view.py]
        Views --> OtherViews[...]
    end
```
