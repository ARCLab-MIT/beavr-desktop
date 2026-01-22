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

## Session Lifecycle Flow

Complete flow of starting and managing a teleoperation session:

```mermaid
flowchart TB
    subgraph UI[Streamlit UI Layer]
        App[app.py<br/>Main Entry]
        Sidebar[Sidebar Configs<br/>Robot/Scene/Streaming]
        SessionCtrl[Session Control<br/>Start/Stop Buttons]
    end

    subgraph Orchestration[Orchestration Layer]
        Orchestrator[SessionOrchestrator<br/>State Machine]
        ProcessMgr[ProcessManager<br/>Subprocess Control]
    end

    subgraph Config[Configuration Layer]
        RobotConfig[Robot Config<br/>YAML Loading]
        SceneConfig[Scene Config<br/>Scene Builder]
        StreamConfig[Streaming Config<br/>LiveKit Setup]
    end

    subgraph Processes[External Processes]
        SimServer[beavr-sim Server<br/>Physics + Viewer]
        TeleopClient[beavr-teleop Client<br/>Detector/Op/Interface]
        LiveKit[LiveKit Docker<br/>Video Streaming]
    end

    subgraph Hardware[Hardware Layer]
        VR[VR Headset<br/>Unity Client]
        Robot[Physical Robot<br/>xArm/Leap/etc]
        Camera[Hardware Camera<br/>OpenCV]
    end

    App --> Sidebar
    Sidebar --> RobotConfig
    Sidebar --> SceneConfig
    Sidebar --> StreamConfig
    SessionCtrl --> Orchestrator
    Orchestrator --> ProcessMgr
    Orchestrator --> RobotConfig
    Orchestrator --> SceneConfig
    Orchestrator --> StreamConfig
    ProcessMgr --> SimServer
    ProcessMgr --> TeleopClient
    Orchestrator --> LiveKit
    TeleopClient <--> VR
    TeleopClient <--> SimServer
    TeleopClient <--> Robot
    Orchestrator --> Camera

    style UI fill:#e1f5ff
    style Orchestration fill:#fff4e1
    style Config fill:#ffe1f5
    style Processes fill:#e1ffe1
    style Hardware fill:#f5e1ff
```

**Session States:**
1. **IDLE** → User clicks "Start Session"
2. **STARTING_SIM** → Launch sim server process
3. **WAITING_FOR_SIM** → Poll discovery endpoint until ready
4. **STARTING_TELEOP** → Launch teleop client process
5. **RUNNING** → All processes active, streaming enabled
6. **STOPPING** → Graceful shutdown of all processes
7. **ERROR** → Handle failures, cleanup, return to IDLE
