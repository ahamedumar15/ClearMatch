"""The graph canvas: a Streamlit component around the locally bundled Cytoscape.js in graph_component/.

The same component instance (same key) receives the current bounded graph on every refresh and applies only the
difference in the browser, so the layout, the zoom and the selection survive live updates.
"""
from pathlib import Path

import streamlit.components.v1 as components

from clearmatch.graph import payload as gp
from clearmatch.ui import labels

_canvas = components.declare_component("clearmatch_graph", path=str(Path(__file__).parent / "graph_component"))

# Second line under a customer node: its graph finding, else its screening alert. Words, not only colour.
STATUS_LABELS = {**{f"finding:{k}": f"Finding: {v.lower()}" for k, v in labels.FINDING_STATUS.items()},
                 **{f"alert:{k}": f"Alert: {v.lower()}" for k, v in labels.ALERT_STATUS.items()}}


def canvas(view: dict, *, key: str, filters: dict, highlight: dict | None = None, selected: str | None = None,
           focus: str | None = None, focus_token: int = 0, layout_token: int = 0, animate: bool = True,
           height: int = 620) -> dict | None:
    """Draw the graph. Returns the officer's last click: {"kind": "node"|"edge"|"evidence"|"none", "id", "t"}."""
    return _canvas(payload=gp.as_json(view), filters=filters, highlight=highlight or {}, selected=selected,
                   focus=focus, focusToken=focus_token, layoutToken=layout_token, animate=animate,
                   statusLabels=STATUS_LABELS, height=height, key=key, default=None)
