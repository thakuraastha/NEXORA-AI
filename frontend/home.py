import html
import streamlit as st
from client import setup, api, steps

setup("Development command center")
st.markdown(
    """<div class="hero"><span class="pill"><span class="dot"></span> YOUR LOCAL AI STUDIO</span><h2>Big ideas start<br>with a simple prompt.</h2><p>Bring your next app to life with local AI. Create, review, and deploy — all from one workspace.</p></div>""",
    unsafe_allow_html=True,
)
left, right = st.columns([1, 1])
left.page_link("pages/2_AI_Generator.py", label="Create your next app", icon=":material/auto_awesome:")
right.page_link("pages/1_Overview.py", label="Explore your projects", icon=":material/folder_open:")
st.markdown(
    '<div class="section-label"><h3>One workspace. Every step.</h3><span>FROM FIRST IDEA TO LIVE APP</span></div>',
    unsafe_allow_html=True,
)
steps(0)
cols = st.columns(3)
for col, icon, heading, detail in [
    (cols[0], "✦", "Make it with AI", "Choose a local model and describe what you want to build."),
    (cols[1], "⌘", "Review with clarity", "Explore your files and findings before you approve a change."),
    (cols[2], "↗", "Release with confidence", "Approve a tested image, then follow its health in real time."),
]:
    col.markdown(
        f'<div class="guide-card"><span class="project-icon">{icon}</span><h3>{heading}</h3><p>{detail}</p></div>',
        unsafe_allow_html=True,
    )
projects = api("GET", "/api/projects")
if projects:
    st.markdown(
        '<div class="section-label"><h3>Pick up where you left off</h3><span>RECENT PROJECTS</span></div>',
        unsafe_allow_html=True,
    )
    cols = st.columns(min(3, len(projects)))
    for col, project in zip(cols, projects[-3:][::-1]):
        name = html.escape(project["name"])
        description = html.escape(project.get("description") or "Your next idea, ready for its next step.")
        col.markdown(
            f'<div class="project-card"><span class="project-icon">⌘</span><h3>{name}</h3><p>{description[:160]}</p><span class="tag">{"Ready for review" if project.get("files") else "New project"}</span></div>',
            unsafe_allow_html=True,
        )
        col.page_link("pages/1_Overview.py", label="Open workspace →")
with st.expander("Connection details"):
    health = api("GET", "/health")
    if health is not None:
        if health.get("service") == "NEXORA AI":
            st.success("NEXORA AI backend connected")
        else:
            st.error(
                "A different service responded at the configured backend URL. Start the NEXORA local runtime or correct BACKEND_URL."
            )
