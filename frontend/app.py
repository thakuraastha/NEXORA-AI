import streamlit as st
from client import workspace_access, apply_theme, apply_pending_token, platform_view
from navigation import GROUPS, visible

st.set_page_config(page_title="NEXORA STUDIO", page_icon=":material/terminal:", layout="wide", initial_sidebar_state="expanded")
apply_theme()
st.logo(
    """<svg xmlns="http://www.w3.org/2000/svg" width="270" height="48" viewBox="0 0 270 48"><rect x="1" y="7" width="34" height="34" rx="10" fill="#D5B893"/><path d="M9 30V17h4l10 13V17h4v13h-4L13 17v13" stroke="#0e1621" stroke-width="2" fill="none"/><text x="47" y="32" font-family="Arial,sans-serif" font-size="23" font-weight="700" letter-spacing="2" fill="#cdd6e4">NEXORA</text><text x="176" y="32" font-family="Arial,sans-serif" font-size="13" fill="#94a3b8">STUDIO</text></svg>""",
    size="large",
)
dashboard = st.Page("home.py", title="Dashboard", icon=":material/dashboard:", default=True)
apply_pending_token()
platform = platform_view()
groups = {group: [st.Page(f"views/{name}.py", title=title, url_path=url) for name, title, url in pages if visible(name, platform)]
          for group, (_, pages) in GROUPS.items()}
groups = {group: pages for group, pages in groups.items() if pages}
page = st.navigation([dashboard] + [p for pages in groups.values() for p in pages], position="hidden")
# Registered URL paths are fixed application identifiers, never user HTML.
st.markdown(f'<style>[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"][href="{page.url_path}"] {{background:#25334A;border-left:2px solid #D5B893;color:#D5B893;}}</style>', unsafe_allow_html=True)
active = next((group for group, pages in groups.items() if any(p.url_path == page.url_path for p in pages)), None)
changed = st.session_state.get("nav.active") != page.url_path
if changed:
    st.session_state["nav.active"] = page.url_path
    if active:
        st.session_state["nav." + active] = True
with st.sidebar:
    st.page_link(dashboard, label="Dashboard", icon=":material/dashboard:")
    for group, pages in groups.items():
        icon = GROUPS[group][0]
        with st.expander(group, key="nav." + group, icon=f":material/{icon}:", on_change="rerun"):
            for child in pages:
                st.page_link(child)
    workspace_access()
page.run()
