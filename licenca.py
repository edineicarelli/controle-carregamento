"""Controle de licença do Controle de Carregamento.

A licença é uma chave assinada (Ed25519) que o fornecedor gera com a
chave privada (ferramenta ``gerar_licenca.py``, que NÃO vai para o
cliente) e o cliente cola na tela de ativação. O sistema só guarda a
chave pública, então ninguém consegue forjar uma licença a partir do
programa instalado. Funciona offline: não precisa de internet no
servidor do cliente para validar.

Formato da chave: ``CC1.<payload base64url>.<assinatura base64url>``
Payload JSON: {"cliente": str, "plano": str, "emitida_em": "AAAA-MM-DD",
"valida_ate": "AAAA-MM-DD", "id": str}
"""

import base64
import hashlib
import json
import os
import urllib.request
from datetime import date, datetime, timedelta

# Chave pública Ed25519 do fornecedor (hex). A privada fica só com o
# fornecedor; trocar o par exige gerar licenças novas para todos.
CHAVE_PUBLICA_HEX = "73d235af086c6bb7611644e9cfc1092d77b8a09cfbdb24f86e0c0d27208b83f4"

DIAS_TESTE = 15          # período de avaliação sem licença
DIAS_ALERTA = 7          # alerta de vencimento próximo
DIAS_TOLERANCIA_OFFLINE = 7  # sem contato com o servidor, mantém liberação
MINUTOS_CACHE_LIBERADO = 5   # reconsulta sozinho: mudou no painel, reflete aqui
MINUTOS_CACHE_BLOQUEADO = 5  # bloqueado reconsulta logo (pagou -> libera)
PREFIXO = "CC1"

# ---------------- Ed25519 (verificação, RFC 8032) ----------------
_Q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * pow(5, _Q - 2, _Q)) % _Q
_BX = _xrecover(_BY)
_B = (_BX, _BY)


def _edwards(p, q):
    x1, y1 = p
    x2, y2 = q
    denom = pow(1 + _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    x3 = (x1 * y2 + x2 * y1) * denom % _Q
    denom = pow(1 - _D * x1 * x2 * y1 * y2, _Q - 2, _Q)
    y3 = (y1 * y2 + x1 * x2) * denom % _Q
    return x3, y3


def _scalarmult(p, e):
    if e == 0:
        return (0, 1)
    q = _scalarmult(p, e // 2)
    q = _edwards(q, q)
    if e & 1:
        q = _edwards(q, p)
    return q


def _decodeint(s):
    return int.from_bytes(s, "little")


def _decodepoint(s):
    y = _decodeint(s) & ((1 << 255) - 1)
    sign = (_decodeint(s) >> 255) & 1
    x = _xrecover(y)
    if x & 1 != sign:
        x = _Q - x
    return (x, y)


def _hint(m):
    return int.from_bytes(hashlib.sha512(m).digest(), "little")


def verificar_assinatura(chave_publica_bytes, mensagem, assinatura):
    """True se a assinatura Ed25519 confere. Nunca levanta exceção."""
    try:
        if len(chave_publica_bytes) != 32 or len(assinatura) != 64:
            return False
        r_bytes = assinatura[:32]
        s = _decodeint(assinatura[32:])
        if s >= _L:
            return False
        a = _decodepoint(chave_publica_bytes)
        r = _decodepoint(r_bytes)
        h = _hint(r_bytes + chave_publica_bytes + mensagem)
        return _scalarmult(_B, s) == _edwards(r, _scalarmult(a, h))
    except Exception:
        return False


# ---------------- Chave de licença ----------------

def _b64decode(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def analisar_chave(chave, chave_publica_hex=None):
    """Valida assinatura e formato. Retorna dict do payload ou None."""
    try:
        partes = (chave or "").strip().split(".")
        if len(partes) != 3 or partes[0] != PREFIXO:
            return None
        payload_bytes = _b64decode(partes[1])
        assinatura = _b64decode(partes[2])
        publica = bytes.fromhex(chave_publica_hex or CHAVE_PUBLICA_HEX)
        if not verificar_assinatura(publica, payload_bytes, assinatura):
            return None
        dados = json.loads(payload_bytes.decode("utf-8"))
        # Campos obrigatórios e datas válidas.
        date.fromisoformat(dados["valida_ate"])
        date.fromisoformat(dados["emitida_em"])
        if not str(dados.get("cliente") or "").strip():
            return None
        return dados
    except Exception:
        return None


# ---------------- Estado gravado no cliente ----------------

def caminho_padrao(db_path=None):
    env = os.environ.get("CONTROLE_LICENSE_PATH")
    if env:
        return env
    if db_path:
        return os.path.join(os.path.dirname(os.path.abspath(db_path)), "licenca.json")
    base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "data", "licenca.json")


def _ler_estado(caminho):
    try:
        with open(caminho, "r", encoding="utf-8") as fh:
            dados = json.load(fh)
        return dados if isinstance(dados, dict) else {}
    except Exception:
        return {}


def _gravar_estado(caminho, estado):
    os.makedirs(os.path.dirname(os.path.abspath(caminho)), exist_ok=True)
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(estado, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, caminho)


def ativar(caminho, chave, chave_publica_hex=None):
    """Ativa uma chave. Retorna (dados, erro)."""
    dados = analisar_chave(chave, chave_publica_hex)
    if not dados:
        return None, "Chave de licença inválida. Confira se copiou a chave inteira."
    if date.fromisoformat(dados["valida_ate"]) < date.today():
        return None, "Esta chave já está vencida. Solicite uma licença nova ao fornecedor."
    estado = _ler_estado(caminho)
    estado["chave"] = chave.strip()
    estado["ativada_em"] = datetime.now().isoformat(timespec="seconds")
    _gravar_estado(caminho, estado)
    return dados, None


def somente_digitos(texto):
    return "".join(c for c in (texto or "") if c.isdigit())


def cnpj_valido(cnpj):
    cnpj = somente_digitos(cnpj)
    if len(cnpj) != 14 or len(set(cnpj)) == 1:
        return False
    for tamanho in (12, 13):
        soma = 0
        peso = tamanho - 7
        for i in range(tamanho):
            soma += int(cnpj[i]) * peso
            peso = peso - 1 if peso > 2 else 9
        resto = soma % 11
        digito = 0 if resto < 2 else 11 - resto
        if digito != int(cnpj[tamanho]):
            return False
    return True


def vincular_cnpj(caminho, cnpj):
    """Vincula o CNPJ da empresa. Retorna (cnpj_digitos, erro)."""
    digitos = somente_digitos(cnpj)
    if not cnpj_valido(digitos):
        return None, "CNPJ inválido. Confira os números digitados."
    estado = _ler_estado(caminho)
    estado["cnpj"] = digitos
    estado.pop("cache_online", None)
    _gravar_estado(caminho, estado)
    return digitos, None


def _consultar_servidor(servidor_url, cnpj, chave_publica_hex=None):
    """Consulta o servidor de licenças e confere a assinatura da resposta.
    Retorna o dict de dados ou None (sem contato/resposta inválida)."""
    try:
        try:
            from versao import APP_VERSION
        except Exception:
            APP_VERSION = ""
        url = servidor_url.rstrip("/") + f"/api/licenca/{cnpj}?versao={APP_VERSION}"
        req = urllib.request.Request(url, headers={"User-Agent": "ControleCarregamento"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            corpo = json.loads(resp.read().decode("utf-8"))
        payload = _b64decode(corpo["payload"])
        assinatura = _b64decode(corpo["assinatura"])
        publica = bytes.fromhex(chave_publica_hex or CHAVE_PUBLICA_HEX)
        if not verificar_assinatura(publica, payload, assinatura):
            return None
        dados = json.loads(payload.decode("utf-8"))
        if dados.get("cnpj") != cnpj:
            return None
        return dados
    except Exception:
        return None


def _status_online(caminho, estado, servidor_url, chave_publica_hex, hoje, base):
    """Licença por CNPJ consultada no servidor do fornecedor.
    O cliente não cola chave: o fornecedor marca o flag de pagamento."""
    cnpj = estado.get("cnpj")
    cache = estado.get("cache_online") or {}
    dados_cache = cache.get("dados")
    consultado_em = cache.get("consultado_em")

    def _cache_fresco():
        if not dados_cache or not consultado_em:
            return False
        try:
            idade = datetime.now() - datetime.fromisoformat(consultado_em)
        except Exception:
            return False
        if dados_cache.get("liberado"):
            return idade < timedelta(minutes=MINUTOS_CACHE_LIBERADO)
        return idade < timedelta(minutes=MINUTOS_CACHE_BLOQUEADO)

    dados = dados_cache if _cache_fresco() else None
    if dados is None:
        dados = _consultar_servidor(servidor_url, cnpj, chave_publica_hex)
        if dados is not None:
            estado["cache_online"] = {
                "dados": dados,
                "consultado_em": datetime.now().isoformat(timespec="seconds"),
            }
            try:
                _gravar_estado(caminho, estado)
            except Exception:
                pass
        else:
            dados = dados_cache  # sem contato: usa a última resposta

    base["cnpj"] = cnpj
    if not dados:
        # Nunca conseguiu falar com o servidor: cai para a avaliação.
        return None

    valida_ate = dados.get("valida_ate")
    dias = (date.fromisoformat(valida_ate) - hoje).days if valida_ate else None
    base.update(cliente=dados.get("empresa"), plano=dados.get("plano"),
                valida_ate=valida_ate, dias_restantes=dias)
    if dados.get("liberado") and dias is not None and dias >= -DIAS_TOLERANCIA_OFFLINE:
        base["estado"] = "valida"
        base["liberado"] = True
        if dias < 0:
            base["alerta"] = ("Licença vencida, em tolerância. Renove a "
                              "mensalidade para não bloquear o sistema.")
        elif dias <= DIAS_ALERTA:
            base["alerta"] = (
                f"Sua licença vence em {dias} dia(s) "
                f"({date.fromisoformat(valida_ate).strftime('%d/%m/%Y')}). "
                "Renove para não bloquear o sistema."
            )
    else:
        base["estado"] = "expirada"
        base["liberado"] = False
        base["alerta"] = dados.get("motivo") or (
            "Licença expirada. Renove a mensalidade para liberar o uso.")
    return base


def status(caminho, exigida=True, chave_publica_hex=None, hoje=None,
           servidor_url=None):
    """Estado da licença para a tela e para o bloqueio.

    Retorna dict com: exigida, estado (desativada|valida|teste|expirada|
    invalida), liberado (bool), cliente, plano, valida_ate, dias_restantes,
    alerta (texto ou None).
    """
    hoje = hoje or date.today()
    base = {
        "exigida": bool(exigida),
        "estado": "desativada",
        "liberado": True,
        "cliente": None,
        "plano": None,
        "valida_ate": None,
        "dias_restantes": None,
        "alerta": None,
        "cnpj": None,
    }
    if not exigida:
        return base

    estado = _ler_estado(caminho)
    servidor_url = servidor_url or os.environ.get("CONTROLE_LICENSE_SERVER_URL", "")
    if servidor_url and estado.get("cnpj"):
        resultado = _status_online(caminho, estado, servidor_url,
                                   chave_publica_hex, hoje, base)
        if resultado is not None:
            return resultado
    chave = estado.get("chave")
    if chave:
        dados = analisar_chave(chave, chave_publica_hex)
        if not dados:
            base.update(estado="invalida", liberado=False,
                        alerta="Licença inválida. Contate o fornecedor para regularizar.")
            return base
        valida_ate = date.fromisoformat(dados["valida_ate"])
        dias = (valida_ate - hoje).days
        base.update(cliente=dados.get("cliente"), plano=dados.get("plano"),
                    valida_ate=dados["valida_ate"], dias_restantes=dias)
        if dias < 0:
            base.update(estado="expirada", liberado=False,
                        alerta=f"Licença expirada em {valida_ate.strftime('%d/%m/%Y')}. "
                               "Renove a mensalidade para liberar o uso.")
        else:
            base["estado"] = "valida"
            if dias <= DIAS_ALERTA:
                base["alerta"] = (
                    f"Sua licença vence em {dias} dia(s) "
                    f"({valida_ate.strftime('%d/%m/%Y')}). Renove para não bloquear o sistema."
                )
        return base

    # Sem licença: período de teste a partir do primeiro uso.
    inicio = estado.get("teste_inicio")
    if not inicio:
        inicio = hoje.isoformat()
        estado["teste_inicio"] = inicio
        try:
            _gravar_estado(caminho, estado)
        except Exception:
            pass
    fim_teste = date.fromisoformat(inicio) + timedelta(days=DIAS_TESTE)
    dias = (fim_teste - hoje).days
    base.update(valida_ate=fim_teste.isoformat(), dias_restantes=dias, plano="Avaliação")
    if dias < 0:
        base.update(estado="expirada", liberado=False,
                    alerta="Período de avaliação encerrado. Ative uma licença para continuar usando.")
    else:
        base["estado"] = "teste"
        base["alerta"] = (
            f"Período de avaliação: restam {dias} dia(s). "
            "Ative a licença para não bloquear o sistema."
        )
    return base
