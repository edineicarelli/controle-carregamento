(() => {
  const body = document.body;
  const userRole = body.dataset.role || "basico";
  const canWrite = userRole === "admin" || userRole === "operador";
  const isAdmin = userRole === "admin";

  const state = {
    filter: "carregar",
    search: "",
    dataInicio: "",
    dataFim: "",
    sortBy: "data_carregamento",
    sortDir: "asc",
    items: [],
    selectedId: null,
    selectedIds: new Set(),
    lastAnchorId: null,
    pendingDeleteId: null,
  };

  // ---------- HELPERS ----------
  function todayIso() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function formatBrDate(iso) {
    if (!iso) return "";
    const parts = iso.slice(0, 10).split("-");
    if (parts.length !== 3) return iso;
    return `${parts[2]}/${parts[1]}/${parts[0]}`;
  }

  function formatBrl(value) {
    const num = Number(value || 0);
    return num.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
  }

  function formatPeso(value) {
    const num = Number(value || 0);
    return num.toLocaleString("pt-BR", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 3,
    });
  }

  // Data de Carregamento de um novo lançamento: hoje + 2 dias corridos;
  // se cair sábado, vai para segunda (+2); domingo, segunda (+1).
  // Espelha data_carregamento_padrao() do app.py. Ex.: hoje 14/12 -> 16/12.
  function defaultDataCarregamentoIso(base = new Date()) {
    const d = new Date(base.getFullYear(), base.getMonth(), base.getDate());
    d.setDate(d.getDate() + 2);
    if (d.getDay() === 6) d.setDate(d.getDate() + 2); // sábado -> segunda
    else if (d.getDay() === 0) d.setDate(d.getDate() + 1); // domingo -> segunda
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  // Calculadora dos campos Valor Frete/Peso: + - * / (x, ÷), parênteses e
  // números em formato brasileiro (1.234,56). Parser próprio, SEM eval.
  // Lança Error com mensagem clara; quem chama mostra toast e NÃO apaga o texto.
  function avaliarExpressao(raw, label) {
    const texto = String(raw ?? "").trim();
    if (!texto) return 0;
    let limpo = texto.replace(/R\$/gi, " ").replace(/kg/gi, " ");
    limpo = limpo.replace(/×/g, "*").replace(/÷/g, "/");
    limpo = limpo.replace(/([0-9,)])\s*x\s*(?=[0-9(])/gi, "$1*");
    limpo = limpo.replace(/\s+/g, "");
    if (!limpo) return 0;

    const tokens = [];
    let i = 0;
    while (i < limpo.length) {
      const ch = limpo[i];
      if (/[0-9.,]/.test(ch)) {
        let j = i;
        while (j < limpo.length && /[0-9.,]/.test(limpo[j])) j++;
        let trecho = limpo.slice(i, j);
        if (trecho.includes(",") && trecho.includes(".")) {
          trecho = trecho.replace(/\./g, "").replace(",", ".");
        } else if (trecho.includes(",")) {
          trecho = trecho.replace(",", ".");
        }
        const num = Number(trecho);
        if (Number.isNaN(num)) throw new Error(`${label} inválido: "${texto}".`);
        tokens.push({ tipo: "num", valor: num });
        i = j;
      } else if ("+-*/()".includes(ch)) {
        tokens.push({ tipo: ch });
        i++;
      } else {
        throw new Error(`${label} inválido: "${texto}".`);
      }
    }

    let pos = 0;
    const olhar = () => (pos < tokens.length ? tokens[pos].tipo : null);
    function expressao() {
      let valor = termo();
      while (olhar() === "+" || olhar() === "-") {
        const op = tokens[pos++].tipo;
        const outro = termo();
        valor = op === "+" ? valor + outro : valor - outro;
      }
      return valor;
    }
    function termo() {
      let valor = fator();
      while (olhar() === "*" || olhar() === "/") {
        const op = tokens[pos++].tipo;
        const outro = fator();
        if (op === "*") valor *= outro;
        else {
          if (outro === 0) throw new Error(`${label}: divisão por zero não é permitida.`);
          valor /= outro;
        }
      }
      return valor;
    }
    function fator() {
      const tipo = olhar();
      if (tipo === "+") { pos++; return fator(); }
      if (tipo === "-") { pos++; return -fator(); }
      if (tipo === "(") {
        pos++;
        const valor = expressao();
        if (olhar() !== ")") throw new Error(`${label} inválido: "${texto}".`);
        pos++;
        return valor;
      }
      if (tipo === "num") return tokens[pos++].valor;
      throw new Error(`${label} inválido: "${texto}".`);
    }

    const resultado = expressao();
    if (pos !== tokens.length) throw new Error(`${label} inválido: "${texto}".`);
    return resultado;
  }

  function parsePesoInput(raw) {
    const n = avaliarExpressao(raw, "Peso");
    if (n < 0) throw new Error("Peso não pode ser negativo.");
    return Math.round(n * 1000) / 1000;
  }

  function parseCurrencyInput(raw) {
    const n = avaliarExpressao(raw, "Valor do frete");
    if (n < 0) throw new Error("Valor do frete não pode ser negativo.");
    return Math.round(n * 100) / 100;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "success") {
    const container = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast toast-${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 3800);
  }

  function formatPlacaValue(raw) {
    const upper = String(raw || "").toUpperCase();
    const parts = upper.split("/");
    const formattedParts = parts.slice(0, 2).map((part, idx) => {
      const clean = part.replace(/[^A-Z0-9]/g, "").slice(0, 7);
      if (clean.length > 3) {
        return `${clean.slice(0, 3)}-${clean.slice(3)}`;
      }
      return clean;
    });
    // Keep trailing '/' while user is typing the second plate
    if (parts.length > 1 && formattedParts[1] === "" && upper.endsWith("/")) {
      return `${formattedParts[0]}/`;
    }
    return formattedParts.filter((p, i) => i === 0 || p.length > 0).join("/");
  }

  async function apiFetch(url, options = {}) {
    const opts = { cache: "no-store", ...options };
    if (opts.body && !(opts.body instanceof FormData)) {
      opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(url, opts);
    if (res.status === 401) {
      window.location.href = "/login";
      throw new Error("Sessão expirada.");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (!String(url).includes("/api/notificacoes")) {
        // O servidor já registrou o erro; reflete no sino sem recarregar.
        atualizarSino();
      }
      throw new Error(data.error || `Erro HTTP ${res.status}`);
    }
    return data;
  }

  // ---------- LIVE CLOCK ----------
  function startClock() {
    const clockEl = document.getElementById("live-clock");
    const tick = () => {
      const now = new Date();
      clockEl.textContent = now.toLocaleTimeString("pt-BR", { hour12: false });
    };
    tick();
    setInterval(tick, 1000);
  }

  // ---------- HEADER FORM ----------
  const form = document.getElementById("carga-form");
  const fCodigo = document.getElementById("f-codigo");
  const fDataCarregamento = document.getElementById("f-data-carregamento");
  const fPlaca = document.getElementById("f-placa");
  const fMotorista = document.getElementById("f-motorista");
  const fTipo = document.getElementById("f-tipo");
  const fDescricao = document.getElementById("f-descricao");
  const fCidade = document.getElementById("f-cidade");
  const fDataLancamento = document.getElementById("f-data-lancamento");
  const fFrete = document.getElementById("f-frete");
  const fPeso = document.getElementById("f-peso");
  const fObservacao = document.getElementById("f-observacao");
  const fCarregado = document.getElementById("f-carregado");
  const btnSalvar = document.getElementById("btn-salvar");
  const btnNovo = document.getElementById("btn-novo");
  const btnExcluirSel = document.getElementById("btn-excluir-selecionado");
  let formDirty = false;
  let salvandoCarga = false;
  let cliqueDescartar = false;

  function focusPlaca() {
    if (!canWrite || !fPlaca || fPlaca.disabled) return;
    const anyModalOpen = document.querySelector(".modal-backdrop:not(.hidden)");
    if (anyModalOpen) return;
    fPlaca.focus();
  }

  function clearFormFields() {
    state.selectedId = null;
    fCodigo.value = "(NOVO)";
    fDataCarregamento.value = defaultDataCarregamentoIso();
    fPlaca.value = "";
    fMotorista.value = "";
    fTipo.value = "";
    fDescricao.value = "";
    fCidade.value = "";
    fDataLancamento.value = todayIso();
    fFrete.value = "R$ 0,00";
    fPeso.value = "0,00";
    fObservacao.value = "";
    fCarregado.checked = false;

    if (btnSalvar) btnSalvar.textContent = "Salvar / Incluir";
    if (btnExcluirSel) btnExcluirSel.disabled = true;
    formDirty = false;
  }

  function resetForm(shouldFocusPlaca = false) {
    clearFormFields();
    state.selectedIds.clear();
    state.lastAnchorId = null;
    updateSelectionUI();
    if (shouldFocusPlaca) focusPlaca();
  }

  function populateForm(item) {
    state.selectedId = item.id;
    fCodigo.value = item.id;
    fDataCarregamento.value = item.data_carregamento || defaultDataCarregamentoIso();
    fPlaca.value = formatPlacaValue(item.placa_veiculo || "");
    fMotorista.value = (item.motorista || "").toUpperCase();

    // Ensure custom type if not in default list
    const tipoVal = (item.tipo_veiculo || "").toUpperCase();
    if (tipoVal && ![...fTipo.options].some((o) => o.value === tipoVal)) {
      const opt = document.createElement("option");
      opt.value = tipoVal;
      opt.textContent = tipoVal;
      fTipo.appendChild(opt);
    }
    fTipo.value = tipoVal;

    fDescricao.value = (item.descricao || "").toUpperCase();
    fCidade.value = (item.cidade || "").toUpperCase();
    fDataLancamento.value = item.data_lancamento || todayIso();
    fFrete.value = formatBrl(item.valor_frete);
    fPeso.value = formatPeso(item.peso);
    fObservacao.value = (item.observacao || "").toUpperCase();
    fCarregado.checked = Boolean(item.carregado);

    if (btnSalvar) btnSalvar.textContent = `Atualizar #${item.id}`;
    if (btnExcluirSel) btnExcluirSel.disabled = false;
    formDirty = false;
  }

  if (!canWrite) {
    form.querySelectorAll("input, select").forEach((el) => {
      el.disabled = true;
    });
  }

  // Real-time uppercase for ALL text inputs, search inputs and textareas across the app (except password, placa mask & frete)
  document.addEventListener("input", (e) => {
    const el = e.target;
    if (!el || !el.tagName) return;
    const isTextField =
      (el.tagName === "INPUT" && (el.type === "text" || el.type === "search")) ||
      el.tagName === "TEXTAREA";
    if (!isTextField) return;
    if (el.id === "f-placa" || el.id === "f-frete" || el.id === "f-peso" || el.readOnly || el.dataset.noUppercase === "true") {
      return;
    }
    const start = el.selectionStart;
    const end = el.selectionEnd;
    const upper = el.value.toUpperCase();
    if (el.value !== upper) {
      el.value = upper;
      if (start !== null && end !== null) {
        el.setSelectionRange(start, end);
      }
    }
  });

  // Plate mask: MIS1597 -> MIS-1597, MAJ0B66 -> MAJ-0B66
  fPlaca.addEventListener("input", () => {
    const pos = fPlaca.selectionStart ?? fPlaca.value.length;
    const rawBefore = fPlaca.value.slice(0, pos).replace(/[^A-Za-z0-9/]/g, "").length;
    const formatted = formatPlacaValue(fPlaca.value);
    if (fPlaca.value !== formatted) {
      fPlaca.value = formatted;
      let count = 0;
      let newPos = 0;
      while (newPos < formatted.length && count < rawBefore) {
        if (/[A-Z0-9/]/.test(formatted[newPos])) count++;
        newPos++;
      }
      fPlaca.setSelectionRange(newPos, newPos);
    }
  });

  fPlaca.addEventListener("blur", () => {
    fPlaca.value = formatPlacaValue(fPlaca.value).replace(/\/$/, "");
  });

  // Com expressão digitada (ex.: 1000+1000), o foco não mexe no texto;
  // ao sair do campo (blur) ou apertar Enter (que avança de campo e gera
  // blur), o resultado é calculado e formatado no próprio campo.
  const temExpressao = (v) => /[+*/x×÷()]/.test(v) || /\d\s*-/.test(v);

  fFrete.addEventListener("focus", () => {
    if (temExpressao(fFrete.value)) return;
    try {
      const val = parseCurrencyInput(fFrete.value);
      fFrete.value = val ? val.toFixed(2).replace(".", ",") : "";
    } catch { /* mantém o texto para o usuário corrigir */ }
  });

  fFrete.addEventListener("blur", () => {
    try {
      fFrete.value = formatBrl(parseCurrencyInput(fFrete.value));
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  fPeso.addEventListener("focus", () => {
    if (temExpressao(fPeso.value)) return;
    try {
      const val = parsePesoInput(fPeso.value);
      fPeso.value = val ? String(val).replace(".", ",") : "";
    } catch { /* mantém o texto para o usuário corrigir */ }
  });

  fPeso.addEventListener("blur", () => {
    try {
      fPeso.value = formatPeso(parsePesoInput(fPeso.value));
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // ---------- IMPORTAR PASTA (XLSX: B6=cidade, D39=peso, U42=frete) ----------
  const btnImportar = document.getElementById("btn-importar");
  const importFolderInput = document.getElementById("import-folder-input");
  if (canWrite && btnImportar && importFolderInput) {
    btnImportar.addEventListener("click", () => {
      importFolderInput.value = "";
      importFolderInput.click();
    });

    importFolderInput.addEventListener("change", async () => {
      const allFiles = [...(importFolderInput.files || [])];
      const xlsxFiles = allFiles
        .filter((f) => {
          const name = f.name || "";
          return name.toLowerCase().endsWith(".xlsx") && !name.startsWith("~$");
        })
        .sort((a, b) =>
          (a.webkitRelativePath || a.name).localeCompare(
            b.webkitRelativePath || b.name,
            "pt-BR"
          )
        );

      if (!xlsxFiles.length) {
        showToast("Nenhum arquivo XLSX foi encontrado na pasta selecionada.", "error");
        registrarErroFrontend(
          "Importação",
          "Nenhum arquivo XLSX foi encontrado na pasta selecionada."
        );
        return;
      }

      const relPath = xlsxFiles[0].webkitRelativePath || "";
      const pasta = relPath.includes("/") ? relPath.split("/")[0] : "";

      const formData = new FormData();
      formData.append("pasta", pasta);
      xlsxFiles.forEach((f) => {
        formData.append("arquivos", f, f.webkitRelativePath || f.name);
      });

      btnImportar.disabled = true;
      btnImportar.textContent = "Importando...";
      try {
        const res = await apiFetch("/api/cargas/importar-pasta", {
          method: "POST",
          body: formData,
        });
        // Preenche o cabeçalho sem salvar: o usuário completa e salva como hoje.
        formDirty = true;
        if (res.descricao) fDescricao.value = res.descricao;
        fCidade.value = res.cidade || "";
        fPeso.value = formatPeso(res.peso);
        fFrete.value = formatBrl(res.valor_frete);
        showToast(
          `Importação concluída: ${res.arquivos} arquivo(s) XLSX lido(s), peso total ${formatPeso(res.peso)}, valor do frete ${formatBrl(res.valor_frete)}. Confira os dados e clique em Salvar / Incluir.`
        );
        (res.avisos || []).forEach((aviso) => showToast(aviso, "error"));
        if ((res.avisos || []).length) atualizarSino();
        focusPlaca();
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btnImportar.disabled = false;
        btnImportar.textContent = "Importar";
        importFolderInput.value = "";
      }
    });
  }

  if (btnNovo) {
    btnNovo.addEventListener("click", () => {
      resetForm(true);
    });
  }

  if (btnExcluirSel) {
    btnExcluirSel.addEventListener("click", () => {
      if (state.selectedId) openDeleteModal(state.selectedId);
    });
  }

  if (canWrite) {
    form.addEventListener("input", () => { formDirty = true; });
    form.addEventListener("change", () => { formDirty = true; });
    document.addEventListener("mousedown", (e) => {
      cliqueDescartar = Boolean(
        e.target.closest("#btn-novo, #btn-excluir-selecionado, #btn-importar")
      );
    }, true);

    // Navigate between form fields with ENTER (and Shift+ENTER backwards)
    const navFields = [
      fDataCarregamento,
      fPlaca,
      fMotorista,
      fTipo,
      fDescricao,
      fCidade,
      fDataLancamento,
      fFrete,
      fPeso,
      fObservacao,
      fCarregado,
      btnSalvar,
    ].filter(Boolean);

    form.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const idx = navFields.indexOf(e.target);
      if (idx === -1) return;
      if (e.target === fObservacao && !e.shiftKey) {
        e.preventDefault();
        salvarCarga();
        return;
      }
      if (e.target === btnSalvar && !e.shiftKey) {
        return; // Allow submit when ENTER is pressed on Salvar button
      }
      e.preventDefault();
      const nextIdx = e.shiftKey ? Math.max(0, idx - 1) : Math.min(navFields.length - 1, idx + 1);
      const target = navFields[nextIdx];
      if (target) {
        target.focus();
        if (target.tagName === "INPUT" && target.type === "text" && target.id !== "f-frete" && target.id !== "f-peso") {
          target.select();
        }
      }
    });

    async function salvarCarga() {
      if (salvandoCarga) return false;
      let valorFreteNum;
      let pesoNum;
      try {
        valorFreteNum = parseCurrencyInput(fFrete.value);
      } catch (err) {
        showToast(err.message, "error");
        registrarErroFrontend("Lançamento", err.message);
        fFrete.focus();
        return false;
      }
      try {
        pesoNum = parsePesoInput(fPeso.value);
      } catch (err) {
        showToast(err.message, "error");
        registrarErroFrontend("Lançamento", err.message);
        fPeso.focus();
        return false;
      }
      // Reflete o resultado do cálculo nos campos antes de salvar.
      fFrete.value = formatBrl(valorFreteNum);
      fPeso.value = formatPeso(pesoNum);
      const payload = {
        data_carregamento: fDataCarregamento.value,
        placa_veiculo: formatPlacaValue(fPlaca.value).replace(/\/$/, ""),
        motorista: fMotorista.value.trim().toUpperCase(),
        tipo_veiculo: fTipo.value.trim().toUpperCase(),
        descricao: fDescricao.value.trim().toUpperCase(),
        cidade: fCidade.value.trim().toUpperCase(),
        data_lancamento: fDataLancamento.value,
        valor_frete: valorFreteNum,
        peso: pesoNum,
        observacao: fObservacao.value.trim().toUpperCase(),
        carregado: fCarregado.checked,
      };

      const requiredChecks = [
        [!payload.data_carregamento, "Data de Carregamento é obrigatória.", fDataCarregamento],
        [!payload.tipo_veiculo, "Tipo de Veículo é obrigatório.", fTipo],
        [!payload.descricao, "Descrição é obrigatória.", fDescricao],
        [!payload.cidade, "Cidade é obrigatória.", fCidade],
        [!payload.data_lancamento, "Data de Lançamento é obrigatória.", fDataLancamento],
        [payload.peso <= 0, "Peso é obrigatório (maior que zero).", fPeso],
      ];
      for (const [invalid, msg, el] of requiredChecks) {
        if (invalid) {
          showToast(msg, "error");
          registrarErroFrontend("Lançamento", msg);
          el.focus();
          return false;
        }
      }

      salvandoCarga = true;
      if (btnSalvar) btnSalvar.disabled = true;
      try {
        if (state.selectedId) {
          const res = await apiFetch(`/api/cargas/${state.selectedId}`, {
            method: "PUT",
            body: payload,
          });
          showToast(res.message);
        } else {
          const res = await apiFetch("/api/cargas", {
            method: "POST",
            body: payload,
          });
          showToast(res.message);
        }
        resetForm(true);
        await loadCargas();
        focusPlaca();
        return true;
      } catch (err) {
        showToast(err.message, "error");
        return false;
      } finally {
        salvandoCarga = false;
        if (btnSalvar) btnSalvar.disabled = false;
      }
    }

    form.addEventListener("submit", (e) => {
      e.preventDefault();
      salvarCarga();
    });

    // Teclas de atalho: F2 Salvar/Incluir, F3 Importar, F12 Excluir.
    document.addEventListener("keydown", (e) => {
      if (e.key !== "F2" && e.key !== "F3" && e.key !== "F12") return;
      if (document.querySelector(".modal-backdrop:not(.hidden)")) return;
      e.preventDefault();
      if (e.key === "F2") {
        salvarCarga();
      } else if (e.key === "F3") {
        if (btnImportar && !btnImportar.disabled) btnImportar.click();
      } else if (state.selectedId) {
        openDeleteModal(state.selectedId);
      } else {
        showToast("Selecione uma carga na lista para excluir (F12).", "error");
      }
    });

    // Ao sair do campo Observações (Tab/Enter/clique fora), salva
    // automaticamente e já inicia um novo lançamento (foco na Placa).
    // Não salva se o usuário voltou para outro campo do formulário ou
    // clicou em Novo/Excluir/Importar (intenção de descartar/trocar).
    fObservacao.addEventListener("blur", (e) => {
      const destino = e.relatedTarget;
      const avancou = destino === fCarregado || destino === btnSalvar;
      const clicouFora = !destino && formDirty && document.hasFocus() && !cliqueDescartar;
      cliqueDescartar = false;
      if (avancou || clicouFora) salvarCarga();
    });
  }

  // ---------- GRID & FILTERS ----------
  const tbody = document.getElementById("cargas-tbody");
  const totalCargasEl = document.getElementById("total-cargas");
  const totalFreteEl = document.getElementById("total-frete");
  const totalPesoEl = document.getElementById("total-peso");
  const viewBadge = document.getElementById("view-badge");
  const searchInput = document.getElementById("search-input");
  const periodoDeInput = document.getElementById("periodo-de");
  const periodoAteInput = document.getElementById("periodo-ate");
  const bulkActionsBar = document.getElementById("bulk-actions-bar");
  const bulkCountEl = document.getElementById("bulk-count");
  const selectionHintEl = document.getElementById("selection-hint");

  function updateSelectionUI() {
    document.querySelectorAll("#cargas-tbody tr[data-id]").forEach((tr) => {
      const id = Number(tr.dataset.id);
      tr.classList.toggle("selected", state.selectedIds.has(id) || id === state.selectedId);
    });

    if (bulkActionsBar && selectionHintEl) {
      const count = state.selectedIds.size;
      if (count > 1) {
        bulkCountEl.textContent = `${count} cargas selecionadas`;
        bulkActionsBar.classList.remove("hidden");
        selectionHintEl.classList.add("hidden");
      } else {
        bulkActionsBar.classList.add("hidden");
        selectionHintEl.classList.remove("hidden");
      }
    }
  }

  async function applyBatchCarregado(ids, carregadoBool) {
    try {
      const res = await apiFetch("/api/cargas/carregado-lote", {
        method: "PATCH",
        body: { ids, carregado: carregadoBool },
      });
      showToast(res.message);
      resetForm(true);
      await loadCargas();
      focusPlaca();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  if (canWrite && bulkActionsBar) {
    document.getElementById("btn-bulk-carregado").addEventListener("click", () => {
      if (state.selectedIds.size) applyBatchCarregado([...state.selectedIds], true);
    });
    document.getElementById("btn-bulk-nao-carregado").addEventListener("click", () => {
      if (state.selectedIds.size) applyBatchCarregado([...state.selectedIds], false);
    });
    document.getElementById("btn-bulk-clear").addEventListener("click", () => {
      resetForm();
    });
  }

  function updateViewBadge() {
    const map = {
      carregar: ["Exibindo: A Carregar", "view-carregar"],
      carregados: ["Exibindo: Carregados (Arquivo)", "view-carregados"],
      todos: ["Exibindo: Todos os Registros", "view-todos"],
    };
    const [label, cls] = map[state.filter] || map.carregar;
    viewBadge.textContent = label;
    viewBadge.className = `view-badge ${cls}`;

    document.getElementById("btn-filter-carregar").classList.toggle("active", state.filter === "carregar");
    document.getElementById("btn-filter-carregados").classList.toggle("active", state.filter === "carregados");
    document.getElementById("btn-filter-todos").classList.toggle("active", state.filter === "todos");
  }

  async function loadCargas() {
    updateViewBadge();
    const params = new URLSearchParams({
      status: state.filter,
      q: state.search,
      sort_by: state.sortBy,
      sort_dir: state.sortDir,
    });
    if (state.dataInicio) params.set("data_inicio", state.dataInicio);
    if (state.dataFim) params.set("data_fim", state.dataFim);
    try {
      const data = await apiFetch(`/api/cargas?${params.toString()}`);
      state.items = data.items || [];
      const visibleIds = new Set(state.items.map((i) => i.id));
      state.selectedIds = new Set([...state.selectedIds].filter((id) => visibleIds.has(id)));
      totalCargasEl.value = data.total_cargas ?? 0;
      totalFreteEl.value = formatBrl(data.total_frete ?? 0);
      if (totalPesoEl) totalPesoEl.value = formatPeso(data.total_peso ?? 0);
      renderTable();
      updateSelectionUI();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function renderTable() {
    const colSpan = canWrite ? 14 : 13;
    if (!state.items.length) {
      tbody.innerHTML = `<tr><td colspan="${colSpan}" class="empty-cell">Nenhuma carga encontrada para este filtro.</td></tr>`;
      return;
    }

    tbody.innerHTML = state.items
      .map((item, idx) => {
        const isSelected = state.selectedIds.has(item.id) || item.id === state.selectedId ? "selected" : "";
        // Linha sutil vermelha separando um dia de carregamento do outro
        // (só faz sentido com a lista ordenada pela Data de Carregamento).
        const mudouData =
          state.sortBy === "data_carregamento" &&
          idx > 0 &&
          item.data_carregamento !== state.items[idx - 1].data_carregamento;
        const rowClass = [isSelected, mudouData ? "data-separador" : ""].filter(Boolean).join(" ");
        const statusBadge = item.carregado
          ? '<span class="status-pill status-sim">Sim</span>'
          : '<span class="status-pill status-nao">Não</span>';

        const actionBtns = canWrite
          ? `<td class="td-center td-actions">
               <div class="row-actions">
                 ${
                   item.carregado
                     ? `<button type="button" class="btn-mini btn-mini-reopen" data-toggle-id="${item.id}" data-next="0" title="Mudar para Não Carregado">Não Carregado</button>`
                     : `<button type="button" class="btn-mini btn-mini-check" data-toggle-id="${item.id}" data-next="1" title="Mudar para Carregado">Carregado</button>`
                 }
                 <button type="button" class="btn-mini btn-mini-del" data-del-id="${item.id}" title="Excluir carga">Excluir</button>
               </div>
             </td>`
          : "";

        return `
          <tr data-id="${item.id}" class="${rowClass}">
            <td class="td-center">${item.id}</td>
            <td class="td-center">${formatBrDate(item.data_carregamento)}</td>
            <td title="${escapeHtml(item.placa_veiculo)}">${escapeHtml(item.placa_veiculo)}</td>
            <td title="${escapeHtml(item.motorista)}">${escapeHtml(item.motorista)}</td>
            <td title="${escapeHtml(item.tipo_veiculo)}">${escapeHtml(item.tipo_veiculo)}</td>
            <td class="td-desc" title="${escapeHtml(item.descricao)}">${escapeHtml(item.descricao)}</td>
            <td title="${escapeHtml(item.cidade)}">${escapeHtml(item.cidade)}</td>
            <td class="td-center">${formatBrDate(item.data_lancamento)}</td>
            <td class="td-right">${formatBrl(item.valor_frete)}</td>
            <td class="td-right">${formatPeso(item.peso)}</td>
            <td title="${escapeHtml(item.observacao)}">${escapeHtml(item.observacao)}</td>
            <td class="td-center">${statusBadge}</td>
            <td class="td-center td-romaneio" title="Romaneio entregue para carregamento">
              <input type="checkbox" class="romaneio-check" data-romaneio-id="${item.id}" ${item.romaneio_entregue ? "checked" : ""} ${canWrite ? "" : "disabled"} aria-label="Romaneio entregue para carregamento da carga ${item.id}" />
            </td>
            ${actionBtns}
          </tr>
        `;
      })
      .join("");
  }

  tbody.addEventListener("click", async (e) => {
    const romaneioCheck = e.target.closest("[data-romaneio-id]");
    if (romaneioCheck) {
      // Marcar/desmarcar R/E não seleciona nem abre a linha.
      if (!canWrite || romaneioCheck.disabled) return;
      const id = Number(romaneioCheck.dataset.romaneioId);
      const marcado = romaneioCheck.checked;
      romaneioCheck.disabled = true;
      try {
        const res = await apiFetch(`/api/cargas/${id}/romaneio`, {
          method: "PATCH",
          body: { romaneio_entregue: marcado },
        });
        const item = state.items.find((x) => x.id === id);
        if (item) item.romaneio_entregue = res.item.romaneio_entregue;
        showToast(
          marcado
            ? "Romaneio entregue para carregamento."
            : `Romaneio da carga #${id} desmarcado.`
        );
      } catch (err) {
        romaneioCheck.checked = !marcado;
        showToast(err.message, "error");
      } finally {
        romaneioCheck.disabled = false;
      }
      return;
    }
    // Clique na área vazia da célula R/E também não muda a seleção.
    if (e.target.closest(".td-romaneio")) return;

    const toggleBtn = e.target.closest("[data-toggle-id]");
    if (toggleBtn && canWrite) {
      if (toggleBtn.disabled) return;
      const id = Number(toggleBtn.dataset.toggleId);
      const next = toggleBtn.dataset.next === "1";

      // Desabilita durante a requisição para evitar clique duplo
      toggleBtn.disabled = true;
      try {
        // If multiple rows are selected and the clicked row is part of the selection, apply to all selected rows
        if (state.selectedIds.size > 1 && state.selectedIds.has(id)) {
          await applyBatchCarregado([...state.selectedIds], next);
          return;
        }

        const res = await apiFetch(`/api/cargas/${id}/carregado`, {
          method: "PATCH",
          body: { carregado: next },
        });
        showToast(res.message);
        if (state.selectedId === id) resetForm();
        await loadCargas();
        focusPlaca();
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        toggleBtn.disabled = false;
      }
      return;
    }

    const delBtn = e.target.closest("[data-del-id]");
    if (delBtn && canWrite) {
      openDeleteModal(Number(delBtn.dataset.delId));
      return;
    }

    // Clique na área vazia da célula de ações não muda a seleção da linha
    if (e.target.closest(".td-actions")) return;

    const row = e.target.closest("tr[data-id]");
    if (!row) return;
    const id = Number(row.dataset.id);
    const item = state.items.find((x) => x.id === id);
    if (!item) return;

    if (canWrite && e.shiftKey) {
      const anchorIdx = state.lastAnchorId !== null
        ? state.items.findIndex((x) => x.id === state.lastAnchorId)
        : 0;
      const targetIdx = state.items.findIndex((x) => x.id === id);
      const start = Math.max(0, Math.min(anchorIdx === -1 ? 0 : anchorIdx, targetIdx));
      const end = Math.max(anchorIdx === -1 ? 0 : anchorIdx, targetIdx);

      if (!e.ctrlKey && !e.metaKey) {
        state.selectedIds.clear();
      }
      for (let i = start; i <= end; i++) {
        state.selectedIds.add(state.items[i].id);
      }
      if (state.selectedIds.size === 1) {
        populateForm(item);
      } else {
        clearFormFields();
      }
      updateSelectionUI();
      return;
    }

    if (canWrite && (e.ctrlKey || e.metaKey)) {
      if (state.selectedIds.has(id)) {
        state.selectedIds.delete(id);
      } else {
        state.selectedIds.add(id);
      }
      state.lastAnchorId = id;
      if (state.selectedIds.size === 1) {
        const onlyId = [...state.selectedIds][0];
        const onlyItem = state.items.find((x) => x.id === onlyId);
        if (onlyItem) populateForm(onlyItem);
      } else {
        clearFormFields();
      }
      updateSelectionUI();
      return;
    }

    state.selectedIds = new Set([id]);
    state.lastAnchorId = id;
    populateForm(item);
    updateSelectionUI();
  });

  // Sort headers
  document.querySelectorAll("#cargas-table thead th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const col = th.dataset.sort;
      if (state.sortBy === col) {
        state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
      } else {
        state.sortBy = col;
        state.sortDir = "asc";
      }
      loadCargas();
    });
  });

  // Bottom bar controls
  document.getElementById("btn-atualizar").addEventListener("click", async () => {
    state.search = "";
    searchInput.value = "";
    state.dataInicio = "";
    state.dataFim = "";
    if (periodoDeInput) periodoDeInput.value = "";
    if (periodoAteInput) periodoAteInput.value = "";
    await loadCargas();
    showToast("Lista atualizada com os registros mais recentes.");
    focusPlaca();
  });
  document.getElementById("btn-filter-carregar").addEventListener("click", async () => {
    state.filter = "carregar";
    state.selectedIds.clear();
    await loadCargas();
    focusPlaca();
  });
  document.getElementById("btn-filter-carregados").addEventListener("click", async () => {
    state.filter = "carregados";
    state.selectedIds.clear();
    await loadCargas();
    focusPlaca();
  });
  document.getElementById("btn-filter-todos").addEventListener("click", async () => {
    state.filter = "todos";
    state.selectedIds.clear();
    await loadCargas();
    focusPlaca();
  });

  function aplicarPeriodo() {
    const de = periodoDeInput ? periodoDeInput.value : "";
    const ate = periodoAteInput ? periodoAteInput.value : "";
    if (de && ate && de > ate) {
      showToast("Período inválido: a data inicial (De) é maior que a data final (Até).", "error");
      return;
    }
    state.dataInicio = de;
    state.dataFim = ate;
    loadCargas();
  }
  if (periodoDeInput) periodoDeInput.addEventListener("change", aplicarPeriodo);
  if (periodoAteInput) periodoAteInput.addEventListener("change", aplicarPeriodo);

  let searchTimer = null;
  document.getElementById("btn-limpar-pesquisa").addEventListener("click", async () => {
    clearTimeout(searchTimer);
    state.search = "";
    searchInput.value = "";
    state.dataInicio = "";
    state.dataFim = "";
    if (periodoDeInput) periodoDeInput.value = "";
    if (periodoAteInput) periodoAteInput.value = "";
    await loadCargas();
    showToast("Pesquisa limpa.");
    searchInput.focus();
  });
  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.search = searchInput.value.trim();
      loadCargas();
    }, 220);
  });

  function exportParams(extra = {}) {
    const params = new URLSearchParams({
      status: state.filter,
      q: state.search,
      sort_by: state.sortBy,
      sort_dir: state.sortDir,
      ...extra,
    });
    if (state.dataInicio) params.set("data_inicio", state.dataInicio);
    if (state.dataFim) params.set("data_fim", state.dataFim);
    return params;
  }

  document.getElementById("btn-excel").addEventListener("click", () => {
    window.location.href = `/api/cargas/export/excel?${exportParams().toString()}`;
  });

  document.getElementById("btn-rel-completo").addEventListener("click", () => {
    window.open(`/api/cargas/export/pdf?${exportParams({ tipo: "completo" }).toString()}`, "_blank");
  });

  document.getElementById("btn-rel-expedicao").addEventListener("click", () => {
    window.open(`/api/cargas/export/pdf?${exportParams({ tipo: "expedicao" }).toString()}`, "_blank");
  });

  // ESC shortcut: close open modal first; otherwise clear form fields & selection and focus Placa
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const sinoPanel = document.getElementById("sino-panel");
    if (sinoPanel && !sinoPanel.classList.contains("hidden")) {
      sinoPanel.classList.add("hidden");
      return;
    }
    const openModals = [...document.querySelectorAll(".modal-backdrop:not(.hidden)")];
    if (openModals.length > 0) {
      openModals.forEach((m) => m.classList.add("hidden"));
      focusPlaca();
      return;
    }
    resetForm(true);
  });

  // ---------- MODALS COMMON ----------
  function openModal(id) {
    document.getElementById(id)?.classList.remove("hidden");
  }
  function closeModal(id) {
    document.getElementById(id)?.classList.add("hidden");
    focusPlaca();
  }

  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.close));
  });

  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        backdrop.classList.add("hidden");
        focusPlaca();
      }
    });
  });

  // ---------- SINO DE ERROS (últimas 24h; histórico só admin) ----------
  const btnSino = document.getElementById("btn-sino");
  const sinoBadge = document.getElementById("sino-badge");
  const sinoPanel = document.getElementById("sino-panel");
  const sinoLista = document.getElementById("sino-lista");
  let sinoItems = [];

  function formatDataHora(raw) {
    if (!raw) return "";
    const [data, hora] = String(raw).split(" ");
    return `${formatBrDate(data)}${hora ? ` ${hora}` : ""}`;
  }

  function atualizarBadgeSino(naoLidas) {
    if (!sinoBadge) return;
    const n = Number(naoLidas || 0);
    sinoBadge.textContent = n > 99 ? "99+" : String(n);
    sinoBadge.classList.toggle("hidden", n <= 0);
  }

  function renderSino() {
    if (!sinoLista) return;
    if (!sinoItems.length) {
      sinoLista.innerHTML =
        '<div class="sino-empty">Nenhum erro nas últimas 24 horas.</div>';
      return;
    }
    sinoLista.innerHTML = sinoItems
      .map(
        (item) => `
        <div class="sino-item${item.lida ? "" : " sino-item-nao-lida"}">
          <div class="sino-item-meta">
            <span class="sino-item-origem">${escapeHtml(item.origem)}</span>
            <span>${escapeHtml(formatDataHora(item.criado_em))}</span>
          </div>
          <div>${escapeHtml(item.mensagem)}</div>
          ${isAdmin && item.usuario_nome ? `<div class="sino-item-usuario">Usuário: ${escapeHtml(item.usuario_nome)}</div>` : ""}
        </div>`
      )
      .join("");
  }

  async function atualizarSino() {
    if (!canWrite || !btnSino) return;
    try {
      const data = await apiFetch("/api/notificacoes");
      sinoItems = data.items || [];
      atualizarBadgeSino(data.nao_lidas);
      renderSino();
    } catch {
      // Silencioso: o sino tenta de novo no próximo ciclo/ação.
    }
  }

  async function registrarErroFrontend(origem, mensagem) {
    if (!canWrite) return;
    try {
      await apiFetch("/api/notificacoes/erro", {
        method: "POST",
        body: { origem, mensagem },
      });
      await atualizarSino();
    } catch {
      // Não interrompe o fluxo por causa do registro do erro.
    }
  }

  if (canWrite && btnSino && sinoPanel) {
    btnSino.addEventListener("click", async (e) => {
      e.stopPropagation();
      const abrindo = sinoPanel.classList.contains("hidden");
      if (!abrindo) {
        sinoPanel.classList.add("hidden");
        return;
      }
      await atualizarSino();
      sinoPanel.classList.remove("hidden");
      const ids = sinoItems.filter((i) => !i.lida).map((i) => i.id);
      if (ids.length) {
        try {
          const res = await apiFetch("/api/notificacoes/marcar-lidas", {
            method: "POST",
            body: { ids },
          });
          sinoItems = sinoItems.map((i) => ({ ...i, lida: true }));
          atualizarBadgeSino(res.nao_lidas);
          renderSino();
        } catch {
          // Mantém o badge; tenta marcar na próxima abertura.
        }
      }
    });

    sinoPanel.addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", () => {
      sinoPanel.classList.add("hidden");
    });

    atualizarSino();
    setInterval(atualizarSino, 60000);
  }

  // Histórico completo de erros (somente administrador)
  if (isAdmin) {
    const errosTbody = document.getElementById("erros-tbody");
    const errosSearch = document.getElementById("erros-search");

    async function loadHistoricoErros() {
      const params = new URLSearchParams({
        q: errosSearch ? errosSearch.value.trim() : "",
      });
      const data = await apiFetch(`/api/notificacoes/historico?${params.toString()}`);
      const items = data.items || [];
      if (!items.length) {
        errosTbody.innerHTML =
          '<tr><td colspan="4" class="empty-cell">Nenhum erro registrado no histórico.</td></tr>';
        return;
      }
      errosTbody.innerHTML = items
        .map(
          (item) => `
          <tr>
            <td>${escapeHtml(formatDataHora(item.criado_em))}</td>
            <td>${escapeHtml(item.usuario_nome || "-")}</td>
            <td><span class="sino-item-origem">${escapeHtml(item.origem)}</span></td>
            <td>${escapeHtml(item.mensagem)}${item.detalhes ? `<div class="hint-text">${escapeHtml(item.detalhes)}</div>` : ""}</td>
          </tr>`
        )
        .join("");
    }

    const btnHistorico = document.getElementById("btn-historico-erros");
    if (btnHistorico) {
      btnHistorico.addEventListener("click", async () => {
        sinoPanel?.classList.add("hidden");
        openModal("modal-erros-historico");
        try {
          await loadHistoricoErros();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
    document
      .getElementById("btn-refresh-erros")
      ?.addEventListener("click", loadHistoricoErros);
    errosSearch?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        loadHistoricoErros();
      }
    });
  }

  // ---------- DELETE MODAL ----------
  function openDeleteModal(id) {
    const item = state.items.find((x) => x.id === id);
    state.pendingDeleteId = id;
    const summary = item
      ? `Carga #${item.id} — ${item.placa_veiculo || "Sem placa"} | ${item.motorista || "Sem motorista"} | ${item.descricao || ""}`
      : `Carga #${id}`;
    document.getElementById("delete-summary").textContent = summary;
    document.getElementById("delete-motivo").value = "";
    openModal("modal-delete");
  }

  document.getElementById("btn-confirm-delete").addEventListener("click", async () => {
    if (!state.pendingDeleteId) return;
    const motivo = document.getElementById("delete-motivo").value.trim();
    try {
      const res = await apiFetch(`/api/cargas/${state.pendingDeleteId}`, {
        method: "DELETE",
        body: { motivo },
      });
      showToast(res.message);
      if (state.selectedId === state.pendingDeleteId) resetForm();
      state.pendingDeleteId = null;
      closeModal("modal-delete");
      await loadCargas();
      focusPlaca();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // ---------- CHANGE OWN PASSWORD ----------
  document.getElementById("btn-open-password").addEventListener("click", () => {
    document.getElementById("password-form").reset();
    openModal("modal-password");
  });

  document.getElementById("password-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiFetch("/api/change-password", {
        method: "POST",
        body: {
          senha_atual: document.getElementById("pw-atual").value,
          nova_senha: document.getElementById("pw-nova").value,
        },
      });
      showToast(res.message);
      closeModal("modal-password");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // ---------- TIPOS DE VEICULOS (ADMIN E OPERADOR) ----------
  if (canWrite) {
    const tipoForm = document.getElementById("tipo-form");
    const tvId = document.getElementById("tv-id");
    const tvNome = document.getElementById("tv-nome");
    const tvAtivo = document.getElementById("tv-ativo");
    const btnSaveTipo = document.getElementById("btn-save-tipo");
    const tiposTbody = document.getElementById("tipos-tbody");
    let tiposCache = [];

    function resetTipoForm() {
      tvId.value = "";
      tvNome.value = "";
      tvAtivo.checked = true;
      btnSaveTipo.textContent = "Incluir Tipo";
    }

    // Atualiza o select do cabeçalho só com os tipos ativos, sem perder
    // o valor que já estiver selecionado no formulário.
    function refreshTipoSelect() {
      const atual = fTipo.value;
      const ativos = tiposCache.filter((t) => t.ativo).map((t) => t.nome);
      fTipo.innerHTML = '<option value="">SELECIONE...</option>';
      ativos.forEach((nome) => {
        const opt = document.createElement("option");
        opt.value = nome;
        opt.textContent = nome;
        fTipo.appendChild(opt);
      });
      if (atual && !ativos.includes(atual)) {
        const opt = document.createElement("option");
        opt.value = atual;
        opt.textContent = atual;
        fTipo.appendChild(opt);
      }
      fTipo.value = atual;
    }

    async function loadTipos() {
      const data = await apiFetch("/api/tipos-veiculo");
      tiposCache = data.items || [];
      if (!tiposCache.length) {
        tiposTbody.innerHTML =
          '<tr><td colspan="5" class="empty-cell">Nenhum tipo de veículo cadastrado.</td></tr>';
      } else {
        tiposTbody.innerHTML = tiposCache
          .map(
            (t) => `
          <tr>
            <td>${t.id}</td>
            <td><strong>${escapeHtml(t.nome)}</strong></td>
            <td>${
              t.ativo
                ? '<span class="status-pill status-sim">Ativo</span>'
                : '<span class="status-pill status-nao">Inativo</span>'
            }</td>
            <td>${escapeHtml(t.atualizado_por || "-")}</td>
            <td>
              <button type="button" class="btn-mini" data-edit-tipo="${t.id}">Editar</button>
              <button type="button" class="btn-mini ${t.ativo ? "btn-mini-del" : "btn-mini-check"}" data-toggle-tipo="${t.id}">
                ${t.ativo ? "Inativar" : "Ativar"}
              </button>
            </td>
          </tr>
        `
          )
          .join("");
      }
      refreshTipoSelect();
    }

    document.getElementById("btn-open-tipos").addEventListener("click", async () => {
      resetTipoForm();
      openModal("modal-tipos");
      try {
        await loadTipos();
        tvNome.focus();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-reset-tipo-form").addEventListener("click", () => {
      resetTipoForm();
      tvNome.focus();
    });

    tipoForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = tvId.value;
      const payload = {
        nome: tvNome.value.trim().toUpperCase(),
        ativo: tvAtivo.checked,
      };
      if (!payload.nome) {
        showToast("Informe o nome do Tipo de Veículo.", "error");
        tvNome.focus();
        return;
      }
      btnSaveTipo.disabled = true;
      try {
        const res = id
          ? await apiFetch(`/api/tipos-veiculo/${id}`, { method: "PUT", body: payload })
          : await apiFetch("/api/tipos-veiculo", { method: "POST", body: payload });
        showToast(res.message);
        resetTipoForm();
        await loadTipos();
        tvNome.focus();
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btnSaveTipo.disabled = false;
      }
    });

    tiposTbody.addEventListener("click", async (e) => {
      const editBtn = e.target.closest("[data-edit-tipo]");
      if (editBtn) {
        const t = tiposCache.find((x) => x.id === Number(editBtn.dataset.editTipo));
        if (!t) return;
        tvId.value = t.id;
        tvNome.value = t.nome;
        tvAtivo.checked = Boolean(t.ativo);
        btnSaveTipo.textContent = "Atualizar Tipo";
        tvNome.focus();
        return;
      }

      const toggleBtn = e.target.closest("[data-toggle-tipo]");
      if (toggleBtn) {
        const t = tiposCache.find((x) => x.id === Number(toggleBtn.dataset.toggleTipo));
        if (!t) return;
        toggleBtn.disabled = true;
        try {
          const res = await apiFetch(`/api/tipos-veiculo/${t.id}`, {
            method: "PUT",
            body: { nome: t.nome, ativo: !t.ativo },
          });
          showToast(
            t.ativo
              ? `Tipo '${t.nome}' inativado. Ele sai da lista de seleção, mas as cargas antigas continuam como estão.`
              : res.message
          );
          if (String(tvId.value) === String(t.id)) resetTipoForm();
          await loadTipos();
        } catch (err) {
          showToast(err.message, "error");
          toggleBtn.disabled = false;
        }
      }
    });
  }

  // ---------- ADMIN: USERS, BACKUPS, LOGS ----------
  if (isAdmin) {
    // --- USERS ---
    const userForm = document.getElementById("user-form");
    const uId = document.getElementById("u-id");
    const uUsername = document.getElementById("u-username");
    const uNome = document.getElementById("u-nome");
    const uPassword = document.getElementById("u-password");
    const uRole = document.getElementById("u-role");
    const uAtivo = document.getElementById("u-ativo");
    const uPwHint = document.getElementById("u-pw-hint");
    const btnSaveUser = document.getElementById("btn-save-user");
    const usersTbody = document.getElementById("users-tbody");
    let usersCache = [];

    function resetUserForm() {
      uId.value = "";
      uUsername.value = "";
      uUsername.disabled = false;
      uNome.value = "";
      uPassword.value = "";
      uRole.value = "basico";
      uAtivo.checked = true;
      uPwHint.textContent = "(obrigatória)";
      btnSaveUser.textContent = "Criar Usuário";
    }

    async function loadUsers() {
      const data = await apiFetch("/api/users");
      usersCache = data.items || [];
      const roleMap = {
        admin: "Administrador",
        operador: "Operador",
        basico: "Básico (Leitura)",
      };
      usersTbody.innerHTML = usersCache
        .map(
          (u) => `
          <tr>
            <td>${u.id}</td>
            <td><strong>${escapeHtml(u.username)}</strong></td>
            <td>${escapeHtml(u.nome)}</td>
            <td>${roleMap[u.role] || u.role}</td>
            <td>${
              u.ativo
                ? '<span class="status-pill status-sim">Ativo</span>'
                : '<span class="status-pill status-nao">Inativo</span>'
            }</td>
            <td>${escapeHtml(u.ultimo_login || "Nunca")}</td>
            <td>
              <button type="button" class="btn-mini" data-edit-user="${u.id}">Editar</button>
              <button type="button" class="btn-mini ${u.ativo ? "btn-mini-del" : "btn-mini-check"}" data-toggle-user="${u.id}">
                ${u.ativo ? "Inativar" : "Ativar"}
              </button>
            </td>
          </tr>
        `
        )
        .join("");
    }

    document.getElementById("btn-open-users").addEventListener("click", async () => {
      resetUserForm();
      openModal("modal-users");
      try {
        await loadUsers();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-reset-user-form").addEventListener("click", resetUserForm);

    userForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = uId.value;
      const payload = {
        username: uUsername.value.trim(),
        nome: uNome.value.trim(),
        password: uPassword.value,
        role: uRole.value,
        ativo: uAtivo.checked,
      };
      try {
        if (id) {
          const res = await apiFetch(`/api/users/${id}`, { method: "PUT", body: payload });
          showToast(res.message);
        } else {
          const res = await apiFetch("/api/users", { method: "POST", body: payload });
          showToast(res.message);
        }
        resetUserForm();
        await loadUsers();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    usersTbody.addEventListener("click", async (e) => {
      const editBtn = e.target.closest("[data-edit-user]");
      if (editBtn) {
        const u = usersCache.find((x) => x.id === Number(editBtn.dataset.editUser));
        if (!u) return;
        uId.value = u.id;
        uUsername.value = u.username;
        uUsername.disabled = true;
        uNome.value = u.nome;
        uPassword.value = "";
        uRole.value = u.role;
        uAtivo.checked = Boolean(u.ativo);
        uPwHint.textContent = "(deixe em branco para manter)";
        btnSaveUser.textContent = `Atualizar ${u.username}`;
        return;
      }

      const toggleBtn = e.target.closest("[data-toggle-user]");
      if (toggleBtn) {
        const u = usersCache.find((x) => x.id === Number(toggleBtn.dataset.toggleUser));
        if (!u) return;
        try {
          const res = await apiFetch(`/api/users/${u.id}`, {
            method: "PUT",
            body: { nome: u.nome, role: u.role, ativo: !u.ativo, password: "" },
          });
          showToast(res.message);
          await loadUsers();
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    // --- BACKUPS ---
    const backupsTbody = document.getElementById("backups-tbody");

    function formatBytes(bytes) {
      if (!bytes) return "0 B";
      const kb = bytes / 1024;
      if (kb < 1024) return `${kb.toFixed(1)} KB`;
      return `${(kb / 1024).toFixed(2)} MB`;
    }

    async function loadBackups() {
      const data = await apiFetch("/api/backups");
      const cfg = data.config || {};
      document.getElementById("bk-auto-ativo").checked = Boolean(cfg.ativo);
      document.getElementById("bk-freq").value = cfg.frequencia || "diario";
      document.getElementById("bk-horario").value = cfg.horario || "23:00";
      document.getElementById("bk-intervalo").value = cfg.intervalo_horas || 24;
      document.getElementById("bk-retencao").value = cfg.retencao_max || 15;
      document.getElementById("bk-last-auto").textContent = `Último backup automático: ${
        cfg.ultimo_backup_auto || "Nenhum realizado ainda"
      }`;

      const items = data.items || [];
      if (!items.length) {
        backupsTbody.innerHTML = '<tr><td colspan="7" class="empty-cell">Nenhum backup registrado.</td></tr>';
        return;
      }
      backupsTbody.innerHTML = items
        .map(
          (b) => `
          <tr>
            <td><strong>${escapeHtml(b.arquivo)}</strong></td>
            <td>${escapeHtml(b.tipo)}</td>
            <td>${formatBytes(b.tamanho_bytes)}</td>
            <td>${escapeHtml(b.criado_por)}</td>
            <td>${escapeHtml(b.criado_em)}</td>
            <td>${escapeHtml(b.observacao)}</td>
            <td>
              ${
                b.existe_disco
                  ? `<a class="btn-mini" href="/api/backups/${encodeURIComponent(b.arquivo)}/download">Baixar</a>
                     <button type="button" class="btn-mini btn-mini-reopen" data-restore-file="${escapeHtml(b.arquivo)}">Restaurar</button>`
                  : '<span class="hint-text">Removido (retenção)</span>'
              }
            </td>
          </tr>
        `
        )
        .join("");
    }

    document.getElementById("btn-open-backups").addEventListener("click", async () => {
      openModal("modal-backups");
      try {
        await loadBackups();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-backup-manual").addEventListener("click", async () => {
      try {
        const obs = document.getElementById("bk-obs").value.trim();
        const res = await apiFetch("/api/backups/manual", {
          method: "POST",
          body: { observacao: obs || "Backup manual" },
        });
        document.getElementById("bk-obs").value = "";
        showToast(res.message);
        await loadBackups();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("backup-config-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await apiFetch("/api/backups/config", {
          method: "POST",
          body: {
            ativo: document.getElementById("bk-auto-ativo").checked,
            frequencia: document.getElementById("bk-freq").value,
            horario: document.getElementById("bk-horario").value,
            intervalo_horas: Number(document.getElementById("bk-intervalo").value),
            retencao_max: Number(document.getElementById("bk-retencao").value),
          },
        });
        showToast(res.message);
        await loadBackups();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    backupsTbody.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-restore-file]");
      if (!btn) return;
      const arquivo = btn.dataset.restoreFile;
      if (
        !confirm(
          `Tem certeza que deseja restaurar o banco de dados a partir de "${arquivo}"?\n\nUm backup de segurança do estado atual será criado automaticamente antes da restauração.`
        )
      ) {
        return;
      }
      try {
        const res = await apiFetch("/api/backups/restore", {
          method: "POST",
          body: { arquivo },
        });
        showToast(res.message);
        await loadBackups();
        await loadCargas();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("upload-restore-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fileInput = document.getElementById("bk-upload-file");
      if (!fileInput.files.length) return;
      if (
        !confirm(
          "Deseja enviar e restaurar este arquivo SQLite? Um backup automático de segurança do estado atual será criado antes."
        )
      ) {
        return;
      }
      const fd = new FormData();
      fd.append("file", fileInput.files[0]);
      try {
        const res = await apiFetch("/api/backups/upload-restore", {
          method: "POST",
          body: fd,
        });
        fileInput.value = "";
        showToast(res.message);
        await loadBackups();
        await loadCargas();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // --- AUDIT LOGS ---
    const logsTbody = document.getElementById("logs-tbody");
    const logsAcao = document.getElementById("logs-acao");
    const logsSearch = document.getElementById("logs-search");

    function formatDetails(raw) {
      try {
        const obj = JSON.parse(raw);
        return JSON.stringify(obj, null, 2);
      } catch {
        return raw;
      }
    }

    async function loadLogs() {
      const params = new URLSearchParams({
        acao: logsAcao.value,
        q: logsSearch.value.trim(),
      });
      const data = await apiFetch(`/api/logs?${params.toString()}`);
      const items = data.items || [];
      if (!items.length) {
        logsTbody.innerHTML = '<tr><td colspan="6" class="empty-cell">Nenhum registro de log encontrado.</td></tr>';
        return;
      }
      logsTbody.innerHTML = items
        .map(
          (l) => `
          <tr>
            <td>${escapeHtml(l.data_hora)}</td>
            <td>${escapeHtml(l.usuario_nome)}</td>
            <td><span class="log-badge log-${escapeHtml(l.acao)}">${escapeHtml(l.acao)}</span></td>
            <td>${escapeHtml(l.entidade)}</td>
            <td>${escapeHtml(l.registro_id || "-")}</td>
            <td><pre class="log-details-pre">${escapeHtml(formatDetails(l.detalhes))}</pre></td>
          </tr>
        `
        )
        .join("");
    }

    document.getElementById("btn-open-logs").addEventListener("click", async () => {
      openModal("modal-logs");
      try {
        await loadLogs();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-refresh-logs").addEventListener("click", loadLogs);
    logsAcao.addEventListener("change", loadLogs);
    logsSearch.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        loadLogs();
      }
    });
  }

  // ---------- INIT ----------
  startClock();
  resetForm();
  loadCargas();
})();
