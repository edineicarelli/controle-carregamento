"""Versão do sistema e origem das atualizações (GitHub Releases).

Ao publicar uma versão nova: suba APP_VERSION aqui e no instalador
(APP_VERSION/VIProductVersion em instalador.nsi), crie a tag no GitHub
(ex.: v1.0.12) e anexe o ControleCarregamento-Instalador.exe na release.
O sistema compara a versão instalada com a última release do
repositório configurado e avisa o administrador quando houver nova.
"""

import os

APP_VERSION = "1.0.15"

# Repositório "usuario/repositorio". Pode ser trocado sem recompilar
# pela variável de ambiente CONTROLE_GITHUB_REPO.
GITHUB_REPO = os.environ.get(
    "CONTROLE_GITHUB_REPO", "edineicarelli/controle-carregamento"
).strip()
