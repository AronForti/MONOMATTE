"""Stampa le firme Gradio 6 che usa app.py (per evitare parametri rimossi)."""
import inspect

import gradio as gr

for name, obj in [("Blocks", gr.Blocks.__init__), ("launch", gr.Blocks.launch), ("Image", gr.Image.__init__),
                  ("Video", gr.Video.__init__), ("Slider", gr.Slider.__init__), ("File", gr.File.__init__),
                  ("Radio", gr.Radio.__init__), ("Button", gr.Button.__init__), ("Textbox", gr.Textbox.__init__)]:
    params = [p for p in inspect.signature(obj).parameters if p not in ("self", "kwargs")]
    print(f"{name}: {', '.join(params)}\n")
print("has gr.update:", hasattr(gr, "update"), "| SelectData:", hasattr(gr, "SelectData"), "| Progress:", hasattr(gr, "Progress"))
