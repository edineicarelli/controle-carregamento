# Controle de Carregamento

Sistema web (Flask + SQLite) para controle de carregamento de cargas por
caminhão: lançamento, lista de carregamento diário, importação de pasta
XLSX (cidade B6, peso D39, frete U42), relatórios Completo e de Expedição
em paisagem, usuários por perfil, backup e sino de erros.

## Rodar em desenvolvimento

```
py -m pip install -r requirements.txt
py app.py
```

Abre em http://127.0.0.1:3445 (porta trocável pela variável `PORT`).
Login inicial: `admin` / `admin123` — troque no primeiro acesso.

## Licença

Com `CONTROLE_LICENSE_REQUIRED=1` (padrão do instalador dos clientes), o
sistema exige licença assinada: sem licença há 15 dias de avaliação;
vencida, o uso é bloqueado com alerta de licença expirada e o
administrador ativa/renova colando a chave em **Licença** no topo.
A validação é offline (assinatura Ed25519, chave pública em `licenca.py`).

## Atualizações e versões

A versão fica em `versao.py` (`APP_VERSION`) e no instalador. Para
publicar: suba a versão nos dois, crie a tag `vX.Y.Z` e uma Release no
GitHub com o `ControleCarregamento-Instalador.exe` anexado. Com
`CONTROLE_GITHUB_REPO` (padrão `edineicarelli/controle-carregamento`), o administrador confere em
**Licença → Verificar atualização** se há versão nova e baixa o
instalador; instalar por cima preserva dados, backups e licença.
