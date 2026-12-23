# Controle de Carregamento — regras do projeto

Responda e explique sempre em português brasileiro, de forma simples e direta.
Faça alterações pequenas, uma tarefa por vez, e diga o que mudou e como testar.

## O sistema

- Controle de carregamento de cargas por caminhão, roda no navegador.
- Backend **Flask** servido com **waitress** na porta **3445**
  (variável de ambiente `PORT` pode trocar; nunca mude o padrão sem pedido
  expresso). Inicia no Windows pelo `iniciar_sistema.bat` (`python app.py`).
- Estrutura: `app.py` (rotas/API), `db.py` (SQLite e esquema),
  `exports.py` (relatórios PDF/Excel), `backup_manager.py` (backup e
  restauração), `templates/` (`index.html`, `login.html`),
  `static/css/style.css`, `static/js/app.js`, `tests/test_app.py`.
  Dependências em `requirements.txt` (Flask, waitress, openpyxl, reportlab);
  não adicione biblioteca nova sem o usuário aprovar antes.
- Banco SQLite em `data\controle_carregamento.db`. Backups em `backups\`.
- Tela: cabeçalho de lançamento (código, data carregamento, placa, motorista,
  tipo de veículo, descrição, cidade, data lançamento, valor frete, peso, carregado,
  observação) e lista abaixo com coluna de Ações (Carregado/Não Carregado e
  Excluir). Botões: Importar (admin/operador), Atualizar, Carregar, Carregados, Todos, Excel,
  Rel. Completo, Rel. Expedição, Pesquisa e período De/Até. Totais de cargas, frete e peso
  acompanham a lista exibida. Datas na tela em dd/mm/aaaa; valores em R$.
- Importação de pasta (botão **Importar**, só admin/operador): o usuário
  seleciona uma pasta; a **Descrição** recebe o nome da pasta, a **Cidade**
  recebe a célula **B6** de cada arquivo **XLSX** (somente .xlsx, ignorando
  temporários `~$...`), juntando com ` - ` e removendo duplicadas, e o
  **Peso** recebe a soma da célula **D39** e **Valor Frete** a soma da célula **U42** de cada XLSX. A importação só
  preenche o cabeçalho, sem salvar; arquivo inválido/sem B6/sem D39/sem U42 gera
  aviso e não interrompe os demais. Endpoint
  `POST /api/cargas/importar-pasta`.
- A coluna `peso` (REAL, padrão 0) é criada por migração automática em
  bancos antigos; nunca remova essa migração.
- **Peso é obrigatório** (maior que zero, com `*` no formulário e exigência
  no backend); **Valor Frete NÃO é obrigatório** (pode ficar zerado, mas
  nunca negativo).
- **Placa Veículo NÃO é obrigatória** (sem `*` no formulário e sem exigência
  no backend); preenchida, continua formatada/maiúscula.
- Coluna **R/E** na listagem: flag `romaneio_entregue` (INTEGER 0/1,
  migração automática em bancos antigos, nunca remova). Checkbox por linha;
  admin/operador marcam/desmarcam via `PATCH /api/cargas/<id>/romaneio`
  (com log `ROMANEIO_ENTREGUE`/`ROMANEIO_DESMARCADO`); básico só vê
  (checkbox desabilitado, API retorna 403). Ao marcar, toast exatamente
  "Romaneio entregue para carregamento."; ao desmarcar, toast de
  desmarcação. Clique no checkbox/célula R/E não seleciona a linha.
  Salvar pelo formulário (PUT) preserva o flag.
- **Data de Carregamento** de novo lançamento (abrir/limpar/após salvar) =
  hoje + 2 dias corridos; se cair sábado, segunda (+2); domingo, segunda
  (+1). Ex.: hoje 14/12 -> 16/12. Regra em `data_carregamento_padrao()`
  (app.py) espelhada em `defaultDataCarregamentoIso()` (app.js) — mude as
  duas juntas. Data de Lançamento continua hoje; editar mantém a data.
- **Calculadora** nos campos Valor Frete e Peso: aceita expressão no
  próprio campo (ex.: `1000+1000`, `2x500`, `(1000-200)/2`, números
  brasileiros `1.234,56`, `R$`/`kg` ignorados); Enter ou sair do campo
  mostra o resultado formatado. Parser próprio nos dois lados
  (`avaliarExpressao` no app.js, `_avaliar_expressao` no app.py) — NUNCA
  use `eval`. Divisão por zero/expressão inválida/resultado negativo:
  toast de erro, texto digitado é mantido e nada é gravado.
- Na listagem ordenada por Data de Carregamento, a primeira linha de cada
  dia novo ganha a classe `data-separador` (linha sutil vermelha no topo,
  separando um dia do outro).
- **Pesquisa por período** de Data de Carregamento: campos De/Até na barra
  inferior, inclusive nas pontas, combinando com status, pesquisa texto e
  ordenação; totais, Excel e relatórios respeitam o período
  (`data_inicio`/`data_fim` em listagem e exports). Botão Atualizar limpa
  período e pesquisa; botão **Limpar Pesquisa** (ao lado da pesquisa)
  limpa pesquisa e período De/Até e recarrega a lista. Período invertido (De > Até) avisa no frontend e o
  backend retorna 400 — nunca listar tudo silenciosamente.
- Relatórios: **todos em formato paisagem** (PDF e Excel, Completo e
  Expedição; Excel com page_setup landscape A4, fitToWidth=1).
  **Completo** tem todas as colunas (inclui Peso), Valor Frete,
  Total Frete e Total Peso.
  **Expedição** é a **Lista de Carregamento Diário** (modelo antigo): A4
  paisagem, faixa de título, colunas CÓD., DATA, PLACA DO VEÍCULO, MOTORISTA,
  TIPO DE VEÍC., DESCRIÇÃO DO PEDIDO, CIDADES DE ENTREGA e OBSERVAÇÕES,
  linhas zebradas, rodapé com data por extenso e "Página X de Y", sem linha
  de total. NÃO mostra valor de frete nem peso. Descrição/cidades/observações
  longas quebram de linha e aparecem COMPLETAS, nunca cortadas (Paragraph
  com escape de XML; linha mais alta que a página vira continuações).
  Endpoints `/api/cargas/export/pdf` e `/api/cargas/export/excel` aceitam
  `?tipo=completo|expedicao` e respeitam `status`, `q`, `sort_by`, `sort_dir`.
- Teclas de atalho (admin/operador, sem modal aberto): **F2** Salvar/Incluir,
  **F3** Importar, **F12** Excluir a carga selecionada (abre a confirmação;
  sem seleção, avisa). ESC limpa o formulário.
- Tela de login moderna em dois painéis (marca azul com o ícone do caminhão
  em `static/img/icone.png` + formulário com mostrar/ocultar senha e aviso
  de Caps Lock), sem fontes externas (funciona offline no servidor) e
  responsiva. Não copie modelos de login de terceiros; só inspiração.
- Ao abrir o sistema numa aba/janela nova, cai na **tela de login** mesmo
  se houver sessão antiga no navegador (trava `cc_aberto` no
  sessionStorage + cookie de sessão não permanente). Atualizar a página
  (F5) na mesma aba mantém o login.
- Ao sair do campo **Observações** (Tab, Enter ou clique fora com o
  formulário alterado), o sistema salva automaticamente e já inicia um
  novo lançamento com foco na Placa. Voltar para outro campo ou clicar em
  Novo/Excluir/Importar não dispara esse salvamento.
- **Sino de erros** no canto superior direito (admin e operador; básico
  não vê): mostra os erros do sistema das **últimas 24 horas** (importação
  sem cidade B6/peso D39/frete U42, validação de lançamento e demais erros
  de API), com badge de não lidas; abrir o painel marca como lidas.
  Admin vê os erros de todos; operador só os dele. Passadas 24h o erro
  some do sino, mas fica gravado para sempre em `notificacoes_erros`
  (nunca apague registros dessa tabela) e só o **administrador** consulta
  o histórico completo pelo botão "Histórico completo" do sino
  (`GET /api/notificacoes/historico`). Leituras por usuário ficam em
  `notificacoes_leituras`.
- Ao alterar `static/js/app.js` ou `static/css/style.css`, incremente a
  versão dos assets (`v='...'`) em `templates/index.html` para evitar cache.

## Regras que não podem quebrar

- Carga marcada como carregada sai da lista "A carregar" e fica em
  "Carregados" (arquivada, nunca apagada).
- Perfis: `admin` faz tudo (usuários, logs, backup, restauração);
  `operador` inclui, altera, exclui e marca carregado;
  `basico` é somente leitura. Nunca libere escrita para o básico.
- Exclusão sempre grava log de auditoria com usuário, data/hora, motivo e
  todos os dados da carga. Só o admin vê os logs.
- Backup manual, backup automático agendado e restauração são só do admin.
  Nunca restaure backup sem confirmação expressa do usuário.
- Deve restar pelo menos um administrador ativo.
- Os botões da coluna Ações usam delegação de clique no `tbody`
  (`[data-toggle-id]` e `[data-del-id]`): não coloque
  `event.stopPropagation()` na célula de ações, senão os botões param de
  responder.

## Cuidados com dados e segurança

- Nunca apague, renomeie ou edite na mão `data\controle_carregamento.db`
  nem a pasta `backups\`. Não leia nem exponha os dados reais do banco.
- Antes de qualquer mudança no banco (nova tabela/coluna), copie o projeto
  e o banco para uma pasta de segurança e avise o usuário.
- Nunca peça, mostre ou grave no código senha, chave de API ou token.
  Não resete senha de usuário nem volte o admin para a senha padrão.
- Não rode comando destrutivo (apagar arquivo/pasta, formatar, matar
  processo) sem explicar antes e o usuário aprovar.
- Ao compartilhar o projeto (zip), exclua `data\*.db`, `backups\`,
  `__pycache__\`, `.env` e ambientes virtuais.

## Como testar sem mexer nos dados reais

1. `python -m py_compile app.py db.py exports.py backup_manager.py` para
   conferir a sintaxe e `node --check static/js/app.js` para o JavaScript.
2. Rode a suíte: `python -m unittest discover -s tests -v`
   (os testes usam banco temporário, não tocam nos dados reais).
3. Para testar de verdade, copie a pasta do projeto para uma pasta de teste,
   apague o `data\controle_carregamento.db` **da cópia** e rode a cópia em
   outra porta (ex.: `set PORT=5001` e depois `python app.py`).
4. Confira: login, incluir carga, botões Carregado/Não Carregado e Excluir
   da coluna Ações, excluir (e o log), perfis admin/operador/básico,
   Importar pasta XLSX (B6/D39/U42), sino de erros (24h) e histórico do admin, Rel. Completo, Rel. Expedição/Lista Diária (sem valores nem peso, descrição completa), Excel, backup e restauração.
- **Licença** (`licenca.py`): chave assinada Ed25519 gerada pelo fornecedor
  fora do projeto (chave privada NUNCA entra no projeto, no instalador ou
  no GitHub; no sistema só fica a chave pública). Exigida só com
  `CONTROLE_LICENSE_REQUIRED=1` (instalador dos clientes); sem licença,
  15 dias de avaliação; vencida/inválida bloqueia tudo (API 403
  `LICENCA_EXPIRADA`, páginas vão para `/licenca`) com alerta, e só o
  admin ativa/renova colando a chave. Alerta de vencimento a 7 dias no
  banner da tela inicial e no sino ao logar. Estado em `licenca.json`
  ao lado do banco (`CONTROLE_LICENSE_PATH` troca o caminho).
- **Versão/atualização**: `APP_VERSION` em `versao.py` anda junto com a
  versão do instalador. `GET /api/atualizacao` (admin) compara com a
  última Release do GitHub (`CONTROLE_GITHUB_REPO=usuario/repositorio`)
  e devolve o link do `.exe`; atualizar é baixar e instalar por cima.
- Repositório Git do projeto com `.gitignore` barrando dados, banco,
  backups, `licenca.json` e qualquer chave privada — nunca force add
  desses arquivos.
- **Licença por CNPJ (online)**: com `CONTROLE_LICENSE_SERVER_URL`
  apontando para o servidor de licenças do fornecedor, o admin do cliente
  informa o CNPJ uma vez em `/licenca` e a liberação vem do flag de
  pagamento no painel do fornecedor — sem colar chave. Resposta assinada
  Ed25519 conferida no cliente; cache de 5min nos dois estados (mudança de validade/flag no painel reflete sozinha no cliente em até 5min, sem verificar manualmente);
  tolerância offline de 7 dias após o vencimento. Chave manual continua
  como alternativa.
