import streamlit as st
from client import workspace_access, apply_theme, apply_pending_token, platform_view
from navigation import GROUPS, visible

st.set_page_config(page_title="NEXORA STUDIO", page_icon=":material/terminal:", layout="wide", initial_sidebar_state="expanded")
apply_theme()
st.logo(
    """<svg xmlns="http://www.w3.org/2000/svg" width="270" height="48" viewBox="0 0 270 48"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#5da8d6"/><stop offset="1" stop-color="#2a6bb5"/></linearGradient></defs><rect x="1" y="7" width="34" height="34" rx="11" fill="url(#g)"/><path d="M10 30V17h4l9 13V17h4v13h-4l-9-13v13" stroke="#ffffff" stroke-width="2" fill="none" stroke-linejoin="round"/><text x="47" y="32" font-family="Inter,Arial,sans-serif" font-size="23" font-weight="700" letter-spacing="2" fill="#4a91c2">NEXORA</text><text x="178" y="32" font-family="Inter,Arial,sans-serif" font-size="12" font-weight="600" letter-spacing="3" fill="#5f93bd">STUDIO</text></svg>""",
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
nav_link = f'[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"][href="{page.url_path}"]'
st.markdown(f"<style>{nav_link}{{background:var(--nx-soft)}}{nav_link} :is(p,span){{color:var(--nx-500)}}</style>", unsafe_allow_html=True)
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
