import streamlit as st

st.set_page_config(page_title="NEXORA · Studio", page_icon="✦", layout="wide")
st.logo(
    """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="48" viewBox="0 0 240 48"><rect x="1" y="7" width="34" height="34" rx="10" fill="#D5B893"/><path d="M9 30V17h4l10 13V17h4v13h-4L13 17v13" stroke="#0e1621" stroke-width="2" fill="none"/><text x="47" y="32" font-family="Arial,sans-serif" font-size="23" font-weight="700" letter-spacing="2" fill="#cdd6e4">NEXORA</text><text x="176" y="32" font-family="Arial,sans-serif" font-size="13" fill="#617891">STUDIO</text></svg>""",
    size="large",
)
pages = {
    "WORKSPACE": [
        st.Page("home.py", title="Home", icon=":material/home:", default=True),
        st.Page("views/1_Overview.py", title="Projects", icon=":material/folder_open:", url_path="Overview"),
        st.Page("views/2_AI_Generator.py", title="Create app", icon=":material/auto_awesome:", url_path="AI_Generator"),
        st.Page("views/3_AST_Review.py", title="Code review", icon=":material/code:", url_path="AST_Review"),
    ],
    "DELIVERY": [
        st.Page("views/11_GitHub_Workspace.py", title="GitHub workspace", icon=":material/folder_data:", url_path="GitHub_Workspace"),
        st.Page("views/4_CI_CD.py", title="Releases", icon=":material/rocket_launch:", url_path="CI_CD"),
        st.Page("views/5_Kubernetes.py", title="Deployments", icon=":material/deployed_code:", url_path="Kubernetes"),
    ],
    "INSIGHTS": [
        st.Page(
            "views/9_Workspace_Operations.py",
            title="Workspace tools",
            icon=":material/settings:",
            url_path="Workspace_Operations",
        ),
        st.Page("views/6_Monitoring.py", title="Monitoring", icon=":material/monitoring:", url_path="Monitoring"),
        st.Page(
            "views/7_AI_Diagnostics.py", title="Troubleshoot", icon=":material/healing:", url_path="AI_Diagnostics"
        ),
        st.Page(
            "views/8_Rollback_History.py", title="Recovery", icon=":material/history:", url_path="Rollback_History"
        ),
        st.Page(
            "views/12_Incident_Memory.py", title="Incident memory", icon=":material/psychology:", url_path="Incident_Memory"
        ),
        st.Page(
            "views/13_Self_Healing.py", title="Self-healing", icon=":material/auto_fix_high:", url_path="Self_Healing"
        ),
        st.Page("views/14_Operations.py", title="Operations", icon=":material/monitor_heart:", url_path="Operations"),
    ],
}
st.navigation(pages).run()
