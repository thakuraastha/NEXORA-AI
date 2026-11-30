from client import setup, project_flow
from assistant import render_assistant

setup("Developer assistant")
p = project_flow(1)
if p:
    render_assistant(p)
