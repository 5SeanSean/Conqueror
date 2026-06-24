# robot

Agentic control layer for the Elegoo Conqueror tank.

## Layers

1. **Transport** (`transport/`) — low-level robot I/O. Mock for now; swap to MQTT/WebSocket when firmware is reflashed.
2. **Perception** (`perception/`) — webcam → llava:7b via Ollama. Returns captions / answers about what the camera sees.
3. **Skills** (`skills/`) — prescripted behaviors composing transport + perception.
4. **MCP server** (`mcp_server/`) — exposes skills as tools for Claude Code.
5. **Dispatcher** (`dispatcher/`) — invokes headless Claude on triggers.

## Run the vertical slice

```powershell
pip install -e .
ollama serve   # if not already running
python -m dispatcher.run "what do you see?"
```

## Next

- Reflash Conqueror with WiFi firmware, swap `transport/mock.py` → real transport.
- Add skills: `nod`, `drive_to_landmark`, `follow`, `find_person`.
- Add Qdrant memory layer for landmarks/people.
