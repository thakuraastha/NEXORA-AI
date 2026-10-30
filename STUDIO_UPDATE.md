# NEXORA Studio interface update — 31 October 2026

The local Streamlit interface now provides grouped Workspace, Delivery, and Insights navigation; a guided home screen; project cards; a light workspace with a dark sidebar; and shared readable controls/cards throughout the app. Workspace credentials and raw connection details live in a collapsed Workspace access section. Existing local backend processes continue independently of page navigation.

Create app includes starter ideas, friendly template names, an installed-model picker, model connection and disk-size details, generation progress, file selection/previews, individual downloads and a complete-project ZIP. The selected local model is passed to the backend for this request and displayed on the generation result. Changing the model never modifies the workspace default. Hosted providers are disabled at the user's request. The live machine currently has one suitable completion model, codellama:latest; additional installed Ollama completion models appear after Refresh models. Embedding-only and remote-backed models are excluded.

## Verified results

- Full suite with real Docker/Kubernetes/GitHub integration flags: **94 passed**.
- After final file-export/source-preview refinements: **39 focused UI/model tests passed**.
- Ruff, AST, configured Bandit and dependency consistency checks passed.
- Browser checks covered all navigation groups and pages, starter-idea behavior, live model discovery, real generation, source preview, ZIP download, pending delivery, and live cluster/Prometheus data.
- A real codellama:latest generation created the unapproved studio-hello project (ID 4), with three analyzed Python files, zero blocking findings and four warnings. It was not published or deployed. Its downloaded ZIP was checked for integrity and all eight expected files.

## CD result

The preceding CD fix has now been verified on GitHub: CI run 41087942700 and CD preparation run 41088610717 both succeeded for d5e00b176275729f45d8628059f514d595eba612. GitHub created pending local delivery request 7443243130. The backend revalidated its workflow and image provenance, and the Releases screen displays it with explicit local approval controls. Preparation success does not mean deployment success. The existing cluster remains healthy on its earlier verified image; no new delivery was approved during this interface update. New successful main CI runs automatically prepare their own approval requests.
