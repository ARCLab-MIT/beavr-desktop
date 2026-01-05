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
