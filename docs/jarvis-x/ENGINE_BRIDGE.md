# Engine bridge

JARVIS X now has an explicit bridge to the existing OpenJarvis inference
engines. Construct the normal OpenJarvis engine instances first, then pass
them under the stable keys `local` and/or `cloud`:

```python
from openjarvis.jarvis_x.engine_bridge import EngineBridge
from openjarvis.jarvis_x.routing import TaskKind

bridge = EngineBridge({"local": local_engine, "cloud": cloud_engine})
selection = bridge.select(TaskKind.CHAT, online=True)

if selection.engine is None:
    print(selection.decision.reason)
else:
    response = selection.engine.generate(messages, model=model_name)
```

The bridge only selects an engine. It does not instantiate providers, choose
a model name, perform web research, or execute computer-control tools. The
caller remains responsible for supplying a model advertised by the selected
engine. Health checks are performed at selection time and exceptions are
treated as an unavailable backend.
