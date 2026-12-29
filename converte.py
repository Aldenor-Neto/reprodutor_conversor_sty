# -*- coding: utf-8 -*-
"""
CONVERSOR YAMAHA SFF1 PARA PSR-E483 - VERSAO 2.0

Novidade: grava substituicoes manuais de timbre e volume CC7 por parte feitas na tela Ajusta Timbres.

Novidades:
- A tela recebe um unico arquivo STY da tela inicial init.py.
- Usa grupos expansivos com checkboxes nativos para selecionar as secoes.
- Mapeia um padrao de origem para Main A e um segundo para Main B do E483.
- Permite selecionar introducao, finalizacao e uma virada para cada Main.
- Inclui previa MIDI com controles Intro/Ending, Main A, Main B e Start/Stop.
- Usa a mesma tabela de correspondencia de timbres do reproduzir.py.
- A reducao CC7 e configuravel de 0% a 100%, com padrao de 50%.
- Inclui navegacao para HOME e para a tela de reproducao.

Instalacao:
    py -m pip install wxPython

Execucao:
    py init.py  (abre o conversor pela tela inicial)

NOTAS:
- Conversao experimental para SFF1 com SMF formato 0, uma faixa e CASM/Ctab.
- Arquivos SFF2/Ctb2 e arquivos com blocos de audio ficam reservados para
  uma etapa posterior.
- O conversor reduz CC7 pelo percentual informado; nao altera velocities,
  CC11, efeitos ou notas.
- A lista interna de bancos e uma verificacao conservadora, nao uma garantia
  de equivalencia sonora de todos os timbres.
"""

from pathlib import Path
from collections import defaultdict
import struct
import re
import threading
import time
import wx

from yamaha_timbres import (
    E483_BANK_PAIRS, map_style_events_for_e483, resolve_e483_voice,
    apply_voice_overrides, apply_channel_volume_adjustments,
    extract_style_track_inventory,
)

try:
    import reproduzir as preview_player
    PREVIEW_IMPORT_ERROR = None
except Exception as error:
    preview_player = None
    PREVIEW_IMPORT_ERROR = error


# ============================================================
# CONFIGURACOES
# ============================================================

OUTPUT_FOLDER_NAME = "Convertidos_PSRE483"
VOLUME_REDUCTION_PERCENT = 50

MAIN_ORDER = ["Main A", "Main B", "Main C", "Main D"]
INTRO_ORDER = ["Intro A", "Intro B", "Intro C"]
ENDING_ORDER = ["Ending A", "Ending B", "Ending C"]
OPTIONAL_FILL_SECTIONS = {"Fill In AA", "Fill In BB", "Fill In CC", "Fill In DD"}
SUPPORTED_FILL_ORDER = ["Fill In AA", "Fill In BB", "Fill In CC", "Fill In DD"]
INTRO_SECTIONS = set(INTRO_ORDER)
ENDING_SECTIONS = set(ENDING_ORDER)
SUPPORTED_SECTIONS = set(MAIN_ORDER) | INTRO_SECTIONS | ENDING_SECTIONS | OPTIONAL_FILL_SECTIONS

# MTrk NAO e um bloco de audio: e uma faixa MIDI.
AUDIO_CHUNKS = {"AASM", "AFIL", "AWAV", "AUDI", "FNRC", "ASEG"}


# ============================================================
# BANCOS E CORRESPONDENCIA DE TIMBRES (modulo yamaha_timbres.py)
# ============================================================

# ============================================================
# NOMES E ALIASES DAS SECOES YAMAHA
# ============================================================

SECTION_ALIASES = {
    # Intro I / II / III
    "introa": "Intro A", "introi": "Intro A", "intro1": "Intro A",
    "intro01": "Intro A", "i1": "Intro A",
    "introb": "Intro B", "introii": "Intro B", "intro2": "Intro B",
    "intro02": "Intro B", "i2": "Intro B",
    "introc": "Intro C", "introiii": "Intro C", "intro3": "Intro C",
    "intro03": "Intro C", "i3": "Intro C",

    # Main A-D
    "maina": "Main A", "ma": "Main A",
    "mainb": "Main B", "mb": "Main B",
    "mainc": "Main C", "mc": "Main C",
    "maind": "Main D", "md": "Main D",

    # Fill A-D, incluindo as formas AA/BB/CC/DD
    "fillinaa": "Fill In AA", "filla": "Fill In AA", "fa": "Fill In AA",
    "fillinbb": "Fill In BB", "fillb": "Fill In BB", "fb": "Fill In BB",
    "fillincc": "Fill In CC", "fillc": "Fill In CC", "fc": "Fill In CC",
    "fillindd": "Fill In DD", "filld": "Fill In DD", "fd": "Fill In DD",
    "fillinba": "Break", "break": "Break", "bk": "Break",

    # Ending I / II / III
    "endinga": "Ending A", "endingi": "Ending A", "ending1": "Ending A",
    "ending01": "Ending A", "e1": "Ending A",
    "endingb": "Ending B", "endingii": "Ending B", "ending2": "Ending B",
    "ending02": "Ending B", "e2": "Ending B",
    "endingc": "Ending C", "endingiii": "Ending C", "ending3": "Ending C",
    "ending03": "Ending C", "e3": "Ending C",
}

ALL_SECTIONS = set(SECTION_ALIASES.values())

# A ordem das opcoes e mantida para apresentar os controles ao NVDA.


# ============================================================
# UTILITARIOS DE BLOCOS
# ============================================================

def read_u32(data, pos):
    return int.from_bytes(data[pos:pos + 4], "big")


def make_chunk(tag, payload):
    if isinstance(tag, str):
        tag = tag.encode("ascii")
    if len(tag) != 4:
        raise ValueError("Identificador de bloco deve ter quatro bytes.")
    return tag + len(payload).to_bytes(4, "big") + payload


def decode_chunks(data):
    chunks = []
    pos = 0
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("Bloco incompleto.")
        tag = data[pos:pos + 4].decode("ascii", errors="replace")
        size = read_u32(data, pos + 4)
        start = pos + 8
        end = start + size
        if end > len(data):
            raise ValueError(f"Tamanho invalido no bloco {tag}.")
        chunks.append((tag, data[start:end]))
        pos = end
    return chunks


def canonical_section(text):
    compact = re.sub(r"[^a-z0-9]", "", text.strip("\x00 \t\r\n").lower())
    if compact.startswith("s") and compact[1:] in SECTION_ALIASES:
        compact = compact[1:]
    return SECTION_ALIASES.get(compact)


def read_vlq(data, pos):
    value = 0
    for _ in range(4):
        if pos >= len(data):
            raise ValueError("Evento MIDI incompleto ao ler VLQ.")
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, pos
    raise ValueError("Valor MIDI VLQ invalido.")


def write_vlq(value):
    if value < 0 or value > 0x0FFFFFFF:
        raise ValueError("Delta time MIDI fora do limite.")
    buffer = [value & 0x7F]
    value >>= 7
    while value:
        buffer.insert(0, (value & 0x7F) | 0x80)
        value >>= 7
    return bytes(buffer)


# ============================================================
# LEITURA E ESCRITA DE UMA FAIXA MIDI
# ============================================================

def parse_track(data):
    events = []
    pos = 0
    absolute_tick = 0
    running_status = None

    while pos < len(data):
        delta, pos = read_vlq(data, pos)
        absolute_tick += delta
        if pos >= len(data):
            raise ValueError("Faixa MIDI incompleta.")

        first = data[pos]
        if first < 0x80:
            if running_status is None:
                raise ValueError("Running status MIDI invalido.")
            status = running_status
            data_pos = pos
        else:
            status = first
            pos += 1
            data_pos = pos

            if 0x80 <= status <= 0xEF:
                running_status = status
            elif status in (0xF0, 0xF7):
                size, payload_pos = read_vlq(data, pos)
                end = payload_pos + size
                if end > len(data):
                    raise ValueError("Mensagem SysEx incompleta.")
                events.append({
                    "tick": absolute_tick, "kind": "sysex",
                    "status": status, "data": bytearray(data[payload_pos:end])
                })
                pos = end
                running_status = None
                continue
            elif status == 0xFF:
                if pos >= len(data):
                    raise ValueError("Evento Meta incompleto.")
                meta_type = data[pos]
                size, payload_pos = read_vlq(data, pos + 1)
                end = payload_pos + size
                if end > len(data):
                    raise ValueError("Evento Meta invalido.")
                events.append({
                    "tick": absolute_tick, "kind": "meta",
                    "meta_type": meta_type,
                    "payload": bytes(data[payload_pos:end])
                })
                pos = end
                running_status = None
                continue
            else:
                lengths = {
                    0xF1: 1, 0xF2: 2, 0xF3: 1, 0xF6: 0,
                    0xF8: 0, 0xF9: 0, 0xFA: 0, 0xFB: 0,
                    0xFC: 0, 0xFD: 0, 0xFE: 0,
                }
                if status not in lengths:
                    raise ValueError(f"Evento MIDI desconhecido: {status:02X}")
                length = lengths[status]
                end = pos + length
                if end > len(data):
                    raise ValueError("Evento MIDI incompleto.")
                events.append({
                    "tick": absolute_tick, "kind": "system",
                    "status": status, "data": bytearray(data[pos:end])
                })
                pos = end
                if status < 0xF8:
                    running_status = None
                continue

        message_type = status & 0xF0
        data_length = 1 if message_type in (0xC0, 0xD0) else 2
        end = data_pos + data_length
        if end > len(data):
            raise ValueError("Mensagem MIDI de canal incompleta.")
        events.append({
            "tick": absolute_tick, "kind": "channel",
            "status": status,
            "data": bytearray(data[data_pos:end])
        })
        pos = end

    if not any(e["kind"] == "meta" and e["meta_type"] == 0x2F for e in events):
        raise ValueError("End of Track nao encontrado.")
    return events


def clone_event(event):
    result = dict(event)
    if "data" in result:
        result["data"] = bytearray(result["data"])
    if "payload" in result:
        result["payload"] = bytes(result["payload"])
    return result


def encode_track(events):
    ordered = sorted(enumerate(events), key=lambda item: (item[1]["tick"], item[0]))
    output = bytearray()
    previous_tick = 0

    for _, event in ordered:
        tick = event["tick"]
        if tick < previous_tick:
            raise ValueError("Ordem temporal MIDI invalida.")
        output.extend(write_vlq(tick - previous_tick))

        if event["kind"] == "channel":
            output.append(event["status"])
            output.extend(event["data"])
        elif event["kind"] == "sysex":
            output.append(event["status"])
            output.extend(write_vlq(len(event["data"])))
            output.extend(event["data"])
        elif event["kind"] == "meta":
            output.extend((0xFF, event["meta_type"]))
            payload = event["payload"]
            output.extend(write_vlq(len(payload)))
            output.extend(payload)
        elif event["kind"] == "system":
            output.append(event["status"])
            output.extend(event["data"])
        else:
            raise ValueError("Tipo de evento MIDI desconhecido.")
        previous_tick = tick
    return bytes(output)


# ============================================================
# MARCADORES DAS SECOES
# ============================================================

def marker_text(event):
    if event["kind"] != "meta" or event["meta_type"] != 0x06:
        return None
    return event["payload"].decode("latin-1", errors="replace").strip("\x00 ")


def find_section_records(events):
    records = []
    versions = set()
    for index, event in enumerate(events):
        text = marker_text(event)
        if text is None:
            continue
        upper = text.strip().upper()
        if upper in ("SFF1", "SFF2"):
            versions.add(upper)
        section = canonical_section(text)
        if section:
            records.append({"index": index, "tick": event["tick"], "name": section})
    return records, versions


# ============================================================
# CASM
# ============================================================

def inspect_casm(payload):
    chunks = decode_chunks(payload)
    sections = set()
    ctab_count = 0
    ctb2_count = 0
    cseg_count = 0

    for tag, body in chunks:
        if tag != "CSEG":
            continue
        cseg_count += 1
        children = decode_chunks(body)
        has_sdec = False
        for child_tag, child_body in children:
            if child_tag == "Sdec":
                has_sdec = True
                text = child_body.decode("latin-1", errors="replace").strip("\x00 ")
                for item in re.split(r"[,;]+", text):
                    section = canonical_section(item)
                    if section:
                        sections.add(section)
            elif child_tag == "Ctab":
                ctab_count += 1
            elif child_tag == "Ctb2":
                ctb2_count += 1
        if not has_sdec:
            raise ValueError("Um CSEG do CASM nao possui Sdec.")

    return {
        "sections": sections,
        "ctab_count": ctab_count,
        "ctb2_count": ctb2_count,
        "cseg_count": cseg_count,
        "valid": cseg_count > 0 and ctab_count > 0,
    }


def rewrite_casm(payload, selected_source_sections, section_renames=None):
    """Filtra/renomeia secoes CASM preservando todas as partes Ctab.

    Alguns Styles agrupam Main e Fill no mesmo CSEG. Para nao perder tabelas
    nem misturar identificadores de secao, o grupo e dividido em CSEG distintos
    quando a selecao inclui os dois tipos.
    """
    section_renames = section_renames or {}
    selected_source_sections = set(selected_source_sections)
    output = bytearray()
    written_sources = set()
    fill_names = {"Fill In AA", "Fill In BB", "Fill In CC", "Fill In DD"}

    for tag, body in decode_chunks(payload):
        if tag != "CSEG":
            output.extend(make_chunk(tag, body))
            continue

        children = decode_chunks(body)
        sdec_text = None
        for child_tag, child_body in children:
            if child_tag == "Sdec":
                sdec_text = child_body.decode("latin-1", errors="replace").strip("\x00 ")
                break
        if sdec_text is None:
            raise ValueError("CSEG sem Sdec.")

        retained_sources = []
        for item in re.split(r"[,;]+", sdec_text):
            source_name = canonical_section(item)
            if source_name in selected_source_sections and source_name not in retained_sources:
                retained_sources.append(source_name)
        if not retained_sources:
            continue

        groups = [
            [name for name in retained_sources if name not in fill_names],
            [name for name in retained_sources if name in fill_names],
        ]
        for group in groups:
            if not group:
                continue
            target_names = []
            for source_name in group:
                target_name = section_renames.get(source_name, source_name)
                if target_name not in target_names:
                    target_names.append(target_name)
            new_children = []
            ctab_count = 0
            for child_tag, child_body in children:
                if child_tag == "Sdec":
                    new_children.append(make_chunk("Sdec", ",".join(target_names).encode("ascii")))
                else:
                    new_children.append(make_chunk(child_tag, child_body))
                    if child_tag == "Ctab":
                        ctab_count += 1
            if ctab_count == 0:
                raise ValueError(
                    "CSEG das secoes " + ", ".join(group) + " nao possui tabelas Ctab."
                )
            output.extend(make_chunk("CSEG", b"".join(new_children)))
            written_sources.update(group)

    missing = selected_source_sections - written_sources
    if missing:
        raise ValueError("CASM convertido sem as secoes: " + ", ".join(sorted(missing)))
    return bytes(output)


# ============================================================
# BANCOS DE TIMBRES
# ============================================================

def analyze_voice_banks(events):
    bank_msb = defaultdict(int)
    bank_lsb = defaultdict(int)
    assignments = set()
    unknown_banks = set()

    for event in events:
        if event["kind"] != "channel":
            continue
        status = event["status"]
        message_type = status & 0xF0
        channel = (status & 0x0F) + 1
        if channel not in range(9, 17):
            continue
        if message_type == 0xB0:
            controller, value = event["data"]
            if controller == 0:
                bank_msb[channel] = value
            elif controller == 32:
                bank_lsb[channel] = value
        elif message_type == 0xC0:
            program = event["data"][0]
            msb = bank_msb[channel]
            lsb = bank_lsb[channel]
            assignments.add((channel, msb, lsb, program))
            if (msb, lsb) not in E483_BANK_PAIRS:
                unknown_banks.add((msb, lsb))
    return sorted(assignments), sorted(unknown_banks)


def remap_unknown_banks(events):
    """Substitui individualmente bancos nao listados no PSR-E483.

    A mesma rotina e utilizada pelo reprodutor durante a previa Yamaha.
    """
    return map_style_events_for_e483(events)


# ============================================================
# VOLUME CC7: REDUCAO CONFIGURAVEL
# ============================================================

def reduce_style_volume(events, reduction_percent=VOLUME_REDUCTION_PERCENT):
    """Reduz CC7 nos canais de acompanhamento 9 a 16 pelo percentual informado."""
    changed = 0
    channel_counts = defaultdict(int)
    factor = (100 - reduction_percent) / 100.0

    for event in events:
        if event["kind"] != "channel":
            continue
        if (event["status"] & 0xF0) != 0xB0:
            continue
        channel = (event["status"] & 0x0F) + 1
        if channel not in range(9, 17):
            continue
        if event["data"][0] != 7:
            continue

        old_value = event["data"][1]
        new_value = max(0, min(127, int(old_value * factor + 0.5)))
        if new_value != old_value:
            event["data"][1] = new_value
            changed += 1
            channel_counts[channel] += 1

    return changed, dict(channel_counts)


# ============================================================
# LEITURA DO ARQUIVO STY
# ============================================================

def read_sty(path):
    raw = Path(path).read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        raise ValueError("Cabecalho MIDI nao encontrado.")
    header_length = read_u32(raw, 4)
    header_end = 8 + header_length
    if header_length < 6 or header_end > len(raw):
        raise ValueError("Cabecalho MIDI invalido.")
    track_count = int.from_bytes(raw[10:12], "big")
    chunks = decode_chunks(raw[header_end:])
    tracks = [body for tag, body in chunks if tag == "MTrk"]
    if len(tracks) != track_count or not tracks:
        raise ValueError("Quantidade de faixas MIDI invalida.")
    return raw[:header_end], chunks, tracks


# ============================================================
# RESOLUCAO DA INTRODUCAO E FINALIZACAO
# ============================================================

def resolve_requested_section(preferred, available, order):
    """Usa a preferida se existir; senao escolhe a primeira disponivel."""
    available = set(available)
    if preferred in available:
        return preferred, False
    for candidate in order:
        if candidate in available:
            return candidate, True
    return None, True


def available_sections_from_file(records, casm_sections):
    midi_sections = {record["name"] for record in records}
    return midi_sections.intersection(casm_sections)


# ============================================================
# ANALISE DO ARQUIVO
# ============================================================

def analyze_style_file(path):
    """Analisa um unico STY. Intro, Ending e Fill sao opcionais."""
    path = Path(path)
    result = {
        "path": path,
        "convertible": False,
        "phase2": False,
        "status": "NAO CONVERTIVEL",
        "reasons": [],
        "warnings": [],
        "sections": [],
        "available_intro": [],
        "available_ending": [],
        "available_main": [],
        "available_fill": [],
        "available_sections": set(),
        "voice_assignments": [],
        "unknown_banks": [],
        "main_count": 0,
        "version": "Desconhecida",
        "volume_events": 0,
    }

    try:
        raw = path.read_bytes()
        if len(raw) < 14 or raw[:4] != b"MThd":
            raise ValueError("Cabecalho MIDI nao encontrado.")

        header_length = read_u32(raw, 4)
        header_end = 8 + header_length
        if header_length < 6 or header_end > len(raw):
            raise ValueError("Cabecalho MIDI invalido.")

        fmt, track_count, division = struct.unpack(">HHH", raw[8:14])
        chunks = decode_chunks(raw[header_end:])
        tracks = [body for tag, body in chunks if tag == "MTrk"]

        if fmt != 0 or track_count != 1 or len(tracks) != 1:
            result["reasons"].append(
                "Esta versao exige SMF formato 0 com uma unica faixa MIDI."
            )
        if division == 0 or (division & 0x8000):
            result["reasons"].append("Resolucao temporal MIDI invalida; e esperado PPQN.")
        if len(tracks) != 1:
            raise ValueError("Nao foi possivel analisar uma faixa MIDI unica.")

        events = parse_track(tracks[0])
        records, versions = find_section_records(events)
        sections = [record["name"] for record in records]
        result["sections"] = list(dict.fromkeys(sections))

        if "SFF2" in versions:
            result["version"] = "SFF2 / SFF GE"
            result["phase2"] = True
            result["reasons"].append("Arquivo SFF2/SFF GE. Reservado para a fase 2.")
        elif "SFF1" in versions:
            result["version"] = "SFF1"
        else:
            result["reasons"].append("Marcador SFF1 nao identificado.")

        audio_tags = [tag for tag, _body in chunks if tag.upper() in AUDIO_CHUNKS]
        if audio_tags:
            result["phase2"] = True
            result["reasons"].append("Blocos especificos de audio: " + ", ".join(audio_tags))

        casm_list = [body for tag, body in chunks if tag == "CASM"]
        casm_info = None
        if len(casm_list) != 1:
            result["reasons"].append("CASM ausente ou duplicado.")
        else:
            casm_info = inspect_casm(casm_list[0])
            if not casm_info["valid"]:
                result["reasons"].append("Estrutura CASM/CSEG/Ctab invalida.")
            if casm_info["ctb2_count"]:
                result["phase2"] = True
                result["reasons"].append("CASM utiliza Ctb2; exige adaptacao na fase 2.")
            if casm_info["ctab_count"]:
                result["warnings"].append(
                    f"Tabelas Ctab encontradas: {casm_info['ctab_count']}."
                )
            else:
                result["reasons"].append("Nenhuma tabela Ctab foi encontrada.")

        if casm_info:
            valid_sections = available_sections_from_file(records, casm_info["sections"])
            result["available_sections"] = valid_sections
            result["available_intro"] = [name for name in INTRO_ORDER if name in valid_sections]
            result["available_ending"] = [name for name in ENDING_ORDER if name in valid_sections]
            result["available_main"] = [name for name in MAIN_ORDER if name in valid_sections]
            result["available_fill"] = [name for name in SUPPORTED_FILL_ORDER if name in valid_sections]
            result["main_count"] = len(result["available_main"])

            if not result["available_main"]:
                result["reasons"].append(
                    "Nenhuma variacao Main foi encontrada simultaneamente no MIDI e no CASM."
                )
            if not result["available_intro"]:
                result["warnings"].append(
                    "Nenhuma introducao disponivel; o estilo sera convertido sem introducao."
                )
            if not result["available_ending"]:
                result["warnings"].append(
                    "Nenhuma finalizacao disponivel; o estilo sera convertido sem finalizacao."
                )
            for fill in SUPPORTED_FILL_ORDER:
                if fill not in valid_sections:
                    result["warnings"].append(
                        f"{fill} ausente; a conversao ocorrera sem essa virada."
                    )
            unsupported = sorted(
                valid_sections - SUPPORTED_SECTIONS,
                key=lambda item: item.casefold(),
            )
            if unsupported:
                result["warnings"].append(
                    "Secoes detectadas, mas nao utilizadas nesta versao: "
                    + ", ".join(unsupported)
                    + "."
                )
        else:
            valid_sections = set()
            result["available_sections"] = set()

        for section in set(sections):
            if sections.count(section) > 1:
                result["reasons"].append(f"Marcador duplicado: {section}.")
        for index in range(len(records) - 1):
            if records[index + 1]["tick"] <= records[index]["tick"]:
                result["reasons"].append(
                    "Existe secao com duracao zero ou ordem temporal invalida."
                )
                break

        if any(tag == "OTSc" for tag, _body in chunks):
            result["warnings"].append(
                "OTSc encontrado. Sera preservado sem conversao de One Touch Setting."
            )

        voices, unknown = analyze_voice_banks(events)
        result["voice_assignments"] = voices
        result["unknown_banks"] = unknown
        if unknown:
            result["warnings"].append(
                "Existem bancos nao reconhecidos pela tabela interna do E483."
            )

        result["volume_events"] = sum(
            1 for event in events
            if event["kind"] == "channel"
            and (event["status"] & 0xF0) == 0xB0
            and event["data"][0] == 7
            and 9 <= ((event["status"] & 0x0F) + 1) <= 16
        )

        sysex_count = sum(event["kind"] == "sysex" for event in events)
        if sysex_count:
            result["warnings"].append(
                f"Mensagens SysEx preservadas: {sysex_count}; dados proprietarios podem exigir revisao."
            )

        if result["phase2"]:
            result["status"] = "FASE 2"
        elif not result["reasons"]:
            result["convertible"] = True
            result["status"] = (
                "CONVERTIVEL - VARIACOES MAIN SELECIONAVEIS"
                if result["main_count"] > 2
                else "CONVERTIVEL - SFF1"
            )
        else:
            result["status"] = "NAO CONVERTIVEL"

    except Exception as error:
        result["convertible"] = False
        result["status"] = "NAO CONVERTIVEL"
        result["reasons"].append(str(error))

    return result


# ============================================================
# CONVERSAO DAS SECOES
# ============================================================

def corresponding_fill_for_main(main_name):
    """Retorna a virada de mesma letra da variacao de origem, quando existir."""
    if not main_name:
        return None
    suffix = main_name[-1].upper()
    candidate = f"Fill In {suffix}{suffix}"
    return candidate if candidate in OPTIONAL_FILL_SECTIONS else None


def build_conversion_selection(
    selected_intro,
    selected_ending,
    available_sections,
    selected_main_sections,
    selected_fill_a=None,
    selected_fill_b=None,
):
    """Gera a ordem de secoes de origem e os nomes de destino Main A/B e Fill A/B."""
    available_sections = set(available_sections)
    selected_main_sections = list(selected_main_sections or [])
    if not selected_main_sections:
        raise ValueError("Selecione um padrao de origem para o Main A.")
    if len(selected_main_sections) > 2:
        raise ValueError("Selecione no maximo dois padroes Main de origem.")
    if len(set(selected_main_sections)) != len(selected_main_sections):
        raise ValueError("O mesmo padrao de origem nao pode ser usado em Main A e Main B.")

    invalid_main = set(selected_main_sections) - set(MAIN_ORDER)
    missing_main = set(selected_main_sections) - available_sections
    if invalid_main or missing_main:
        raise ValueError(
            "Variacao Main indisponivel: "
            + ", ".join(sorted(invalid_main | missing_main))
        )

    if selected_intro and selected_intro not in available_sections:
        raise ValueError(f"Introducao nao disponivel: {selected_intro}.")
    if selected_ending and selected_ending not in available_sections:
        raise ValueError(f"Finalizacao nao disponivel: {selected_ending}.")

    for fill in (selected_fill_a, selected_fill_b):
        if fill and (fill not in OPTIONAL_FILL_SECTIONS or fill not in available_sections):
            raise ValueError(f"Virada nao disponivel: {fill}.")
    if selected_fill_a and selected_fill_a == selected_fill_b:
        raise ValueError("Escolha viradas diferentes para os slots A e B.")

    source_order = []
    rename_map = {}

    if selected_intro:
        source_order.append(selected_intro)

    source_main_a = selected_main_sections[0]
    source_order.append(source_main_a)
    rename_map[source_main_a] = "Main A"
    if selected_fill_a:
        source_order.append(selected_fill_a)
        rename_map[selected_fill_a] = "Fill In AA"

    if len(selected_main_sections) > 1:
        source_main_b = selected_main_sections[1]
        source_order.append(source_main_b)
        rename_map[source_main_b] = "Main B"
        if selected_fill_b:
            source_order.append(selected_fill_b)
            rename_map[selected_fill_b] = "Fill In BB"
    elif selected_fill_b:
        raise ValueError("Selecione um Main B de origem antes de escolher a Virada B.")

    if selected_ending:
        source_order.append(selected_ending)

    target_order = [rename_map.get(name, name) for name in source_order]
    return source_order, rename_map, target_order


def convert_sections(
    events,
    selected_intro,
    selected_ending,
    available_sections,
    selected_main_sections=None,
    selected_fill_sections=None,
    selected_fill_a=None,
    selected_fill_b=None,
):
    """Monta o estilo com Main A/B de destino e viradas associadas a cada slot."""
    records, versions = find_section_records(events)
    if "SFF1" not in versions or "SFF2" in versions:
        raise ValueError("O arquivo nao pertence ao perfil SFF1 desta versao.")

    available_sections = set(available_sections)
    record_by_name = {}
    for record in records:
        name = record["name"]
        if name in record_by_name:
            raise ValueError(f"Marcador duplicado: {name}.")
        record_by_name[name] = record

    if selected_main_sections is None:
        selected_main_sections = [name for name in MAIN_ORDER if name in available_sections][:2]
    else:
        selected_main_sections = list(selected_main_sections)

    # Compatibilidade com chamadas antigas que enviavam uma lista de viradas.
    if selected_fill_a is None and selected_fill_b is None and selected_fill_sections is not None:
        fill_list = list(selected_fill_sections)
        selected_fill_a = fill_list[0] if fill_list else None
        selected_fill_b = fill_list[1] if len(fill_list) > 1 else None
    elif selected_fill_a is None and selected_fill_b is None and selected_fill_sections is None:
        selected_fill_a = corresponding_fill_for_main(
            selected_main_sections[0] if selected_main_sections else None
        )
        if selected_fill_a not in available_sections:
            selected_fill_a = None
        selected_fill_b = corresponding_fill_for_main(
            selected_main_sections[1] if len(selected_main_sections) > 1 else None
        )
        if selected_fill_b not in available_sections:
            selected_fill_b = None

    source_order, rename_map, target_order = build_conversion_selection(
        selected_intro,
        selected_ending,
        available_sections,
        selected_main_sections,
        selected_fill_a,
        selected_fill_b,
    )

    missing_records = set(source_order) - set(record_by_name)
    if missing_records:
        raise ValueError("Secoes sem marcador MIDI: " + ", ".join(sorted(missing_records)))

    end_ticks = [
        event["tick"] for event in events
        if event["kind"] == "meta" and event["meta_type"] == 0x2F
    ]
    if not end_ticks:
        raise ValueError("End of Track nao encontrado.")
    final_tick = max(end_ticks)

    first_record = min(records, key=lambda item: item["index"])
    output_events = []
    for event in events[:first_record["index"]]:
        if event["kind"] == "meta" and event["meta_type"] == 0x2F:
            continue
        output_events.append(clone_event(event))

    destination_tick = first_record["tick"]
    fill_names = set(OPTIONAL_FILL_SECTIONS)

    for source_section in source_order:
        record = record_by_name[source_section]
        start_index = record["index"]
        start_tick = record["tick"]

        next_records = [item for item in records if item["index"] > start_index]
        if next_records:
            next_record = min(next_records, key=lambda item: item["index"])
            end_index = next_record["index"]
            end_tick = next_record["tick"]
        else:
            end_index = len(events)
            end_tick = final_tick

        if end_tick <= start_tick:
            raise ValueError(f"Duracao invalida na secao {source_section}.")

        is_fill = source_section in fill_names
        target_section = rename_map.get(source_section, source_section)

        for event in events[start_index:end_index]:
            if event["kind"] == "meta" and event["meta_type"] == 0x2F:
                continue
            new_event = clone_event(event)
            new_event["tick"] = destination_tick + event["tick"] - start_tick
            if (
                new_event["kind"] == "meta"
                and new_event.get("meta_type") == 0x06
                and source_section in rename_map
            ):
                new_event["payload"] = target_section.encode("ascii")
            output_events.append(new_event)

        destination_tick += end_tick - start_tick

    output_events.append({
        "tick": destination_tick,
        "kind": "meta",
        "meta_type": 0x2F,
        "payload": b"",
    })
    return output_events, target_order


def convert_one_file(
    source_path,
    destination_path,
    preferred_intro=None,
    preferred_ending=None,
    remap_unknown_voices=True,
    selected_main_sections=None,
    selected_fill_sections=None,
    selected_intro=None,
    selected_ending=None,
    reduction_percent=VOLUME_REDUCTION_PERCENT,
    selected_fill_a=None,
    selected_fill_b=None,
    track_adjustments=None,
):
    """Converte um STY e remapeia os padroes de origem para Main A/B do E483."""
    source_path = Path(source_path)
    analysis = analyze_style_file(source_path)
    if not analysis["convertible"]:
        raise ValueError(
            "Arquivo nao aprovado na analise: " + "; ".join(analysis["reasons"])
        )

    available = set(analysis["available_sections"])
    intro_fallback = False
    ending_fallback = False

    if selected_intro is None and preferred_intro:
        selected_intro, intro_fallback = resolve_requested_section(
            preferred_intro, analysis["available_intro"], INTRO_ORDER
        )
    if selected_ending is None and preferred_ending:
        selected_ending, ending_fallback = resolve_requested_section(
            preferred_ending, analysis["available_ending"], ENDING_ORDER
        )

    if selected_main_sections is None:
        selected_main_sections = list(analysis["available_main"][:2])
    else:
        selected_main_sections = list(selected_main_sections)

    if selected_fill_a is None and selected_fill_b is None and selected_fill_sections is not None:
        fill_list = list(selected_fill_sections)
        selected_fill_a = fill_list[0] if fill_list else None
        selected_fill_b = fill_list[1] if len(fill_list) > 1 else None
    elif selected_fill_a is None and selected_fill_b is None and selected_fill_sections is None:
        selected_fill_a = corresponding_fill_for_main(
            selected_main_sections[0] if selected_main_sections else None
        )
        if selected_fill_a not in analysis["available_fill"]:
            selected_fill_a = None
        selected_fill_b = corresponding_fill_for_main(
            selected_main_sections[1] if len(selected_main_sections) > 1 else None
        )
        if selected_fill_b not in analysis["available_fill"]:
            selected_fill_b = None

    source_order, rename_map, target_order = build_conversion_selection(
        selected_intro,
        selected_ending,
        available,
        selected_main_sections,
        selected_fill_a,
        selected_fill_b,
    )

    try:
        reduction_percent = int(reduction_percent)
    except (TypeError, ValueError):
        raise ValueError("A reducao de volume deve ser um numero inteiro entre 0 e 100.")
    if not 0 <= reduction_percent <= 100:
        raise ValueError("A reducao de volume deve ficar entre 0% e 100%.")

    header, chunks, tracks = read_sty(source_path)
    raw = source_path.read_bytes()
    fmt, track_count, _division = struct.unpack(">HHH", raw[8:14])
    if fmt != 0 or track_count != 1 or len(tracks) != 1:
        raise ValueError("O arquivo precisa ser SMF formato 0 com uma faixa.")

    casm_payloads = [body for tag, body in chunks if tag == "CASM"]
    if len(casm_payloads) != 1:
        raise ValueError("CASM ausente ou duplicado.")

    events = parse_track(tracks[0])
    converted_events, selected_target_sections = convert_sections(
        events,
        selected_intro,
        selected_ending,
        available,
        selected_main_sections=selected_main_sections,
        selected_fill_a=selected_fill_a,
        selected_fill_b=selected_fill_b,
        selected_fill_sections=[],
    )

    adjustments = track_adjustments or {}
    remapped = []
    if remap_unknown_voices:
        converted_events, remapped = map_style_events_for_e483(converted_events)
    converted_events = apply_voice_overrides(
        converted_events, adjustments.get("voice_overrides", {})
    )
    converted_events = apply_channel_volume_adjustments(
        converted_events, adjustments.get("channel_volumes", {})
    )
    changed_volume, volume_by_channel = reduce_style_volume(
        converted_events,
        reduction_percent=reduction_percent,
    )

    new_track = encode_track(converted_events)
    new_casm = rewrite_casm(casm_payloads[0], set(source_order), rename_map)

    output = bytearray(header)
    track_written = False
    casm_written = False
    for tag, body in chunks:
        if tag == "MTrk":
            output.extend(make_chunk("MTrk", new_track))
            track_written = True
        elif tag == "CASM":
            output.extend(make_chunk("CASM", new_casm))
            casm_written = True
        else:
            output.extend(make_chunk(tag, body))

    if not track_written or not casm_written:
        raise ValueError("Falha ao reconstruir MIDI/CASM.")

    destination_path = Path(destination_path)
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if len(output) > 50 * 1024:
        raise ValueError(
            f"O arquivo convertido teria {len(output) / 1024:.1f} KB, acima do limite de 50 KB adotado para o PSR-E483. "
            "Selecione menos secoes ou um arquivo de origem menor."
        )

    temporary_path = destination_path.with_suffix(destination_path.suffix + ".tmp")
    temporary_path.write_bytes(output)
    try:
        # Reabre a saida com o mesmo leitor usado pela HOME. A validacao ocorre
        # antes de substituir/criar o arquivo definitivo.
        import reproduzir as _reproduzir_validator
        _reproduzir_validator.read_sty_file(temporary_path)
        temporary_path.replace(destination_path)
    except Exception:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "destination": destination_path,
        "intro_used": selected_intro,
        "ending_used": selected_ending,
        "main_used": list(selected_main_sections),
        "main_mapping": {
            "Main A": selected_main_sections[0],
            **({"Main B": selected_main_sections[1]} if len(selected_main_sections) > 1 else {}),
        },
        "fills_used": [name for name in (selected_fill_a, selected_fill_b) if name],
        "fill_mapping": {
            **({"Virada A": selected_fill_a} if selected_fill_a else {}),
            **({"Virada B": selected_fill_b} if selected_fill_b else {}),
        },
        "intro_fallback": intro_fallback,
        "ending_fallback": ending_fallback,
        "selected_sections": selected_target_sections,
        "source_sections": source_order,
        "section_renames": rename_map,
        "volume_reduction_percent": reduction_percent,
        "volume_events_changed": changed_volume,
        "volume_by_channel": volume_by_channel,
        "remapped": remapped,
        "size": len(output),
    }


# ============================================================
# INTERFACE WX PYTHON - UM ARQUIVO RECEBIDO DA TELA INICIAL
# ============================================================

DARK_COLORS = {
    "window": wx.Colour(18, 22, 29),
    "panel": wx.Colour(24, 29, 38),
    "surface": wx.Colour(31, 38, 49),
    "field": wx.Colour(13, 17, 23),
    "text": wx.Colour(238, 242, 247),
    "muted": wx.Colour(190, 199, 211),
}


def apply_dark_theme(window):
    """Aplica o tema sem pintar os controles nativos de selecao/expansao."""
    try:
        if isinstance(window, wx.Frame):
            window.SetBackgroundColour(DARK_COLORS["window"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.TextCtrl):
            window.SetBackgroundColour(DARK_COLORS["field"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.Button):
            window.SetBackgroundColour(DARK_COLORS["surface"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, (wx.Panel, wx.ScrolledWindow)):
            window.SetBackgroundColour(DARK_COLORS["panel"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.StaticText):
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.Choice):
            window.SetBackgroundColour(DARK_COLORS["field"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.SpinCtrl):
            window.SetBackgroundColour(DARK_COLORS["field"])
            window.SetForegroundColour(DARK_COLORS["text"])
        # wx.CheckBox e wx.CollapsiblePane ficam com a aparencia nativa do Windows.
    except (AttributeError, RuntimeError):
        pass

    try:
        children = window.GetChildren()
    except (AttributeError, RuntimeError):
        children = []
    for child in children:
        apply_dark_theme(child)
    try:
        window.Refresh()
    except (AttributeError, RuntimeError):
        pass


class ConversionConfirmDialog(wx.Dialog):
    """Confirmacao acessivel com nome de arquivo editavel antes da conversao."""

    def __init__(self, parent, title, information, default_filename, output_dir):
        super().__init__(parent, title=title, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)
        info = wx.TextCtrl(
            panel, value=information,
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(650, 250),
        )
        info.SetName("Informacoes e configuracao da conversao")
        outer.Add(info, 1, wx.EXPAND | wx.ALL, 10)
        outer.Add(wx.StaticText(panel, label="Nome do arquivo de saida (a extensao .sty sera acrescentada):"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        self.filename = wx.TextCtrl(panel, value=default_filename)
        self.filename.SetName("Nome do arquivo STY que sera criado")
        outer.Add(self.filename, 0, wx.EXPAND | wx.ALL, 10)
        folder = wx.StaticText(panel, label=f"Pasta de destino: {output_dir}")
        folder.SetName(f"Pasta onde o arquivo convertido sera salvo: {output_dir}")
        folder.Wrap(630)
        outer.Add(folder, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        # Os botoes precisam ter o mesmo pai (panel) dos demais controles
        # gerenciados por este sizer. CreateButtonSizer() cria botoes filhos
        # do wx.Dialog; adiciona-los ao sizer do panel provoca a assertion
        # CheckExpectedParentIs/SetContainingWindow no wxPython.
        button_row = wx.BoxSizer(wx.HORIZONTAL)
        button_row.AddStretchSpacer(1)

        self.cancel_button = wx.Button(panel, id=wx.ID_CANCEL, label="Cancelar")
        self.cancel_button.SetName("Cancelar a conversao e fechar esta janela")
        self.cancel_button.Bind(wx.EVT_BUTTON, self._on_cancel)
        button_row.Add(self.cancel_button, 0, wx.RIGHT, 8)

        self.ok_button = wx.Button(panel, id=wx.ID_OK, label="Converter")
        self.ok_button.SetName("Confirmar o nome do arquivo e iniciar a conversao")
        self.ok_button.SetDefault()
        self.ok_button.Bind(wx.EVT_BUTTON, self._on_ok)
        button_row.Add(self.ok_button, 0)

        outer.Add(button_row, 0, wx.EXPAND | wx.ALL, 10)
        panel.SetSizer(outer)
        self.SetMinSize((700, 430))
        self.SetSize((740, 500))
        self.filename.SetFocus()
        self.filename.SetSelection(-1, -1)

    def _on_ok(self, event):
        if self.IsModal():
            self.EndModal(wx.ID_OK)

    def _on_cancel(self, event):
        if self.IsModal():
            self.EndModal(wx.ID_CANCEL)

    def get_filename(self):
        name = self.filename.GetValue().strip()
        name = re.sub(r'[<>:"/\\|?*]', '_', name).strip(' .')
        if not name:
            raise ValueError("Digite um nome valido para o arquivo de saida.")
        if not name.lower().endswith('.sty'):
            name += '.sty'
        return name


class ConverterFrame(wx.Frame):
    """Conversor de um STY, com selecao expansivel e previa ao estilo do teclado."""

    def __init__(self, source_path=None, analysis=None, on_home=None, on_player=None,
                 track_adjustments=None, playback_preferences=None):
        super().__init__(
            None,
            title="Conversor Yamaha SFF1 para PSR-E483",
            size=(1060, 960),
        )
        self.SetMinSize((900, 720))

        self.source_path = Path(source_path) if source_path else None
        self.analysis = analysis
        self.on_home_callback = on_home
        self.on_player_callback = on_player
        self.track_adjustments = track_adjustments if isinstance(track_adjustments, dict) else {
            "voice_overrides": {}, "channel_volumes": {}
        }
        self.playback_preferences = playback_preferences if isinstance(playback_preferences, dict) else {}
        self._navigating = False
        self.closing = False

        if self.source_path is None and isinstance(self.analysis, dict):
            analysis_path = self.analysis.get("path")
            if analysis_path:
                self.source_path = Path(analysis_path)
        if self.analysis is None and self.source_path is not None:
            self.analysis = analyze_style_file(self.source_path)
        if self.analysis is None:
            self.analysis = {
                "path": self.source_path,
                "convertible": False,
                "status": "AGUARDANDO ARQUIVO",
                "reasons": ["Nenhum arquivo STY foi recebido da tela inicial."],
                "warnings": [],
                "sections": [],
                "available_sections": set(),
                "available_intro": [],
                "available_ending": [],
                "available_main": [],
                "available_fill": [],
                "main_count": 0,
                "volume_events": 0,
                "voice_assignments": [],
            }

        self.intro_checks = {}
        self.main_a_checks = {}
        self.main_b_checks = {}
        self.fill_a_checks = {}
        self.fill_b_checks = {}
        self.ending_checks = {}
        self.selection_controls = []
        self.expander_controls = []
        self.expander_by_key = {}
        self.expander_base_titles = {}

        self.preview_analysis = None
        self.preview_error = None
        self.preview_devices = []
        self.preview_profile_user_selected = False
        self.preview_output = None
        self.preview_device_id = None
        self.preview_thread = None
        self.preview_stop_event = None
        self.preview_token = 0
        self.preview_lock = threading.Lock()
        self.preview_request_id = 0
        self.preview_request_target = "A"
        self.preview_ending_requested = False
        self.preview_start_slot = "A"
        self.preview_intro_armed = True

        if preview_player is None:
            self.preview_error = str(PREVIEW_IMPORT_ERROR or "Modulo reproduzir.py indisponivel.")
        elif self.source_path is not None and self.source_path.exists():
            try:
                self.preview_analysis = preview_player.read_sty_file(self.source_path)
            except Exception as error:
                self.preview_error = str(error)

        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)

        # Navegacao superior.
        self.home_button = wx.Button(panel, label="Voltar para HOME (tela inicial)")
        self.home_button.SetName("Voltar para a tela inicial HOME")
        self.home_button.SetToolTip("Fecha o conversor e retorna a HOME com o arquivo preservado.")
        self.home_button.Bind(wx.EVT_BUTTON, self.on_go_home)
        outer.Add(self.home_button, 0, wx.ALL, 8)

        title = wx.StaticText(panel, label="CONVERSOR YAMAHA SFF1 PARA PSR-E483")
        title_font = title.GetFont()
        title_font.SetPointSize(title_font.GetPointSize() + 2)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        outer.Add(title, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        description = wx.StaticText(
            panel,
            label=(
                "Escolha quais padroes do arquivo de origem serao usados como Main A e Main B do E483. "
                "Cada grupo pode ser expandido. As caixas de selecao dentro dos grupos sao controles nativos."
            ),
        )
        description.Wrap(1000)
        outer.Add(description, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        filename = self.source_path.name if self.source_path else "Nenhum arquivo recebido"
        self.file_label = wx.StaticText(panel, label=f"Arquivo recebido da HOME: {filename}")
        self.file_label.SetName(f"Arquivo STY recebido da HOME: {filename}")
        self.file_label.Wrap(1000)
        outer.Add(self.file_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        # Configuracoes gerais.
        options_box = wx.StaticBoxSizer(wx.VERTICAL, panel, "Opcoes de conversao")
        volume_row = wx.BoxSizer(wx.HORIZONTAL)
        volume_row.Add(
            wx.StaticText(panel, label="Reducao de volume CC7 (%):"),
            0,
            wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
            8,
        )
        self.volume_spin = wx.SpinCtrl(
            panel, min=0, max=100, initial=VOLUME_REDUCTION_PERCENT, size=(100, -1)
        )
        self.volume_spin.SetName("Percentual de reducao do volume CC7, de zero a cem; valor herdado do reprodutor")
        inherited_reduction = self.playback_preferences.get("reduction_percent")
        if inherited_reduction is not None:
            self.volume_spin.SetValue(max(0, min(100, int(inherited_reduction))))
        volume_row.Add(self.volume_spin, 0, wx.ALIGN_CENTER_VERTICAL)
        volume_row.Add(
            wx.StaticText(panel, label="Padrao: 50%. Digite ou ajuste de 0 a 100."),
            0,
            wx.ALIGN_CENTER_VERTICAL | wx.LEFT,
            10,
        )
        options_box.Add(volume_row, 0, wx.ALL, 7)

        self.remap_check = wx.CheckBox(
            panel,
            label="Substituir somente timbres incompatíveis com o PSR-E483",
        )
        self.remap_check.SetName(
            "Ajustar somente timbres com banco nao reconhecido no PSR-E483; manter os demais"
        )
        self.remap_check.SetValue(bool(self.playback_preferences.get("remap_voices", True)))
        options_box.Add(self.remap_check, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)
        remap_note = wx.StaticText(
            panel,
            label=(
                "Os bancos reconhecidos sao preservados. Para um banco nao listado, "
                "somente aquele timbre e ajustado: partes melodicas usam banco 0/0 "
                "com o mesmo Program Change; partes de bateria recebem um kit do E483. "
                "A equivalencia exata de amostra/sonoridade nao e garantida."
            ),
        )
        remap_note.Wrap(980)
        options_box.Add(remap_note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)
        outer.Add(options_box, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        sections_label = wx.StaticText(panel, label="SECOES DO ARQUIVO - EXPANDA O GRUPO PARA ESCOLHER:")
        outer.Add(sections_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sections_hint = wx.StaticText(
            panel,
            label=(
                "Use Enter ou Espaco no grupo para expandir/recolher. Dentro dele, use Tab e Espaco "
                "para percorrer e marcar as caixas. Cada grupo aceita uma escolha, exceto Main B e viradas, que podem ficar vazios."
            ),
        )
        sections_hint.Wrap(1000)
        outer.Add(sections_hint, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        self.sections_panel = wx.ScrolledWindow(panel, style=wx.VSCROLL)
        self.sections_panel.SetName("Grupos expansivos de selecao das secoes do ritmo")
        self.sections_panel.SetScrollRate(0, 20)
        self.sections_sizer = wx.BoxSizer(wx.VERTICAL)
        self.sections_panel.SetSizer(self.sections_sizer)
        outer.Add(self.sections_panel, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.build_section_expanders()

        selected_label = wx.StaticText(panel, label="DETALHAMENTO DA SELECAO:")
        outer.Add(selected_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.selection_details = wx.TextCtrl(
            panel,
            value="Nenhuma secao selecionada.",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 100),
        )
        self.selection_details.SetName("Resumo das secoes e do mapeamento de origem para o PSR-E483")
        outer.Add(self.selection_details, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        # Previa interativa: comportamentos basicos dos botoes do teclado.
        preview_box = wx.StaticBoxSizer(wx.VERTICAL, panel, "PREVIA DO RITMO - CONTROLES COMO NO TECLADO")
        preview_device_row = wx.BoxSizer(wx.HORIZONTAL)
        preview_device_row.Add(
            wx.StaticText(panel, label="Saida MIDI:"),
            0,
            wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
            8,
        )
        self.preview_device_choice = wx.Choice(panel, choices=[])
        self.preview_device_choice.SetName("Dispositivo de saida MIDI para a previa")
        self.preview_device_choice.Bind(wx.EVT_CHOICE, self.on_preview_device_changed)
        preview_device_row.Add(self.preview_device_choice, 1, wx.EXPAND)
        self.preview_refresh_button = wx.Button(panel, label="Atualizar saidas MIDI")
        self.preview_refresh_button.SetName("Atualizar dispositivos MIDI disponiveis")
        self.preview_refresh_button.Bind(wx.EVT_BUTTON, self.on_refresh_preview_devices)
        preview_device_row.Add(self.preview_refresh_button, 0, wx.LEFT, 8)
        preview_box.Add(preview_device_row, 0, wx.EXPAND | wx.ALL, 6)

        preview_profile_row = wx.BoxSizer(wx.HORIZONTAL)
        preview_profile_row.Add(
            wx.StaticText(panel, label="Perfil de timbres da previa:"),
            0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8
        )
        self.preview_profile_choice = wx.Choice(
            panel, choices=["Windows GM", "Yamaha PSR-E483"]
        )
        self.preview_profile_choice.SetName(
            "Perfil de timbres da previa: Windows GM ou gerador interno Yamaha PSR-E483"
        )
        self.preview_profile_choice.SetSelection(1)
        self.preview_profile_choice.Bind(wx.EVT_CHOICE, self.on_preview_profile_choice)
        preview_profile_row.Add(self.preview_profile_choice, 1, wx.EXPAND)
        preview_box.Add(preview_profile_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        preview_options_row = wx.BoxSizer(wx.HORIZONTAL)
        preview_options_row.Add(
            wx.StaticText(panel, label="Andamento da previa (BPM):"),
            0,
            wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
            8,
        )
        default_bpm = 120
        if self.preview_analysis:
            default_bpm = self.preview_analysis.get("base_bpm", 120)
        self.preview_bpm_spin = wx.SpinCtrl(panel, min=30, max=300, initial=default_bpm, size=(90, -1))
        self.preview_bpm_spin.SetName("Andamento da previa em batidas por minuto")
        preview_options_row.Add(self.preview_bpm_spin, 0, wx.ALIGN_CENTER_VERTICAL)
        preview_box.Add(preview_options_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        preview_buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.intro_ending_button = wx.Button(panel, label="INTRO / FINALIZACAO")
        self.intro_ending_button.SetName("Armar introducao antes de iniciar ou solicitar finalizacao durante a previa")
        self.intro_ending_button.SetToolTip(
            "Com a previa parada, alterna a introducao para o proximo Start. "
            "Durante a previa, solicita a finalizacao selecionada e para ao concluir."
        )
        self.intro_ending_button.Bind(wx.EVT_BUTTON, self.on_preview_intro_ending)
        preview_buttons.Add(self.intro_ending_button, 0, wx.RIGHT, 6)

        self.main_a_preview_button = wx.Button(panel, label="MAIN A")
        self.main_a_preview_button.SetName("Selecionar Main A; durante a previa solicita a troca para Main A")
        self.main_a_preview_button.Bind(wx.EVT_BUTTON, lambda event: self.on_preview_main(event, "A"))
        preview_buttons.Add(self.main_a_preview_button, 0, wx.RIGHT, 6)

        self.main_b_preview_button = wx.Button(panel, label="MAIN B")
        self.main_b_preview_button.SetName("Selecionar Main B; durante a previa solicita a troca para Main B")
        self.main_b_preview_button.Bind(wx.EVT_BUTTON, lambda event: self.on_preview_main(event, "B"))
        preview_buttons.Add(self.main_b_preview_button, 0, wx.RIGHT, 6)

        self.start_stop_button = wx.Button(panel, label="START")
        self.start_stop_button.SetName("Iniciar ou parar a previa do ritmo")
        self.start_stop_button.Bind(wx.EVT_BUTTON, self.on_preview_start_stop)
        preview_buttons.Add(self.start_stop_button, 0)
        preview_box.Add(preview_buttons, 0, wx.ALL, 6)

        self.preview_status = wx.StaticText(panel, label="Previa pronta. Por padrao, o Start comeca pela introducao selecionada.")
        self.preview_status.SetName("Estado da previa MIDI")
        self.preview_status.Wrap(990)
        preview_box.Add(self.preview_status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 7)
        outer.Add(preview_box, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        details_label = wx.StaticText(panel, label="ANALISE E OBSERVACOES DO ARQUIVO:")
        outer.Add(details_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.details = wx.TextCtrl(
            panel,
            value=self.format_details(self.analysis),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 120),
        )
        self.details.SetName("Analise de compatibilidade, timbres e observacoes do arquivo")
        outer.Add(self.details, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        compatibility_label = wx.StaticText(panel, label="TIMBRES INCOMPATIVEIS E SUBSTITUICOES SUGERIDAS:")
        outer.Add(compatibility_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.compatibility_details = wx.TextCtrl(
            panel, value=self.format_voice_compatibility(),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 105),
        )
        self.compatibility_details.SetName("Lista de trilhas com timbres incompatíveis e substituicoes propostas para o PSR-E483")
        outer.Add(self.compatibility_details, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        action_row = wx.BoxSizer(wx.HORIZONTAL)
        self.convert_button = wx.Button(panel, label="Converter arquivo STY")
        self.convert_button.SetName("Converter o arquivo STY recebido da tela inicial")
        self.convert_button.Bind(wx.EVT_BUTTON, self.on_convert)
        action_row.Add(self.convert_button, 0, wx.ALL, 6)
        outer.Add(action_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # Navegacao inferior.
        bottom_navigation = wx.BoxSizer(wx.HORIZONTAL)
        bottom_navigation.AddStretchSpacer(1)
        self.player_button = wx.Button(panel, label="Ir para a tela de REPRODUCAO")
        self.player_button.SetName("Fechar o conversor e abrir a tela de reproducao")
        self.player_button.SetToolTip("Abre o reprodutor com o mesmo arquivo carregado na HOME.")
        self.player_button.Bind(wx.EVT_BUTTON, self.on_go_player)
        bottom_navigation.Add(self.player_button, 0, wx.ALL, 6)
        outer.Add(bottom_navigation, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)

        self.status = wx.StaticText(panel, label="Pronto.")
        self.status.SetName("Estado do conversor")
        self.status.Wrap(1000)
        outer.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        panel.SetSizer(outer)
        self.CreateStatusBar()
        self.SetStatusText("Arquivo recebido da tela inicial.")

        apply_dark_theme(self)
        try:
            self.GetStatusBar().SetBackgroundColour(DARK_COLORS["surface"])
            self.GetStatusBar().SetForegroundColour(DARK_COLORS["text"])
        except (AttributeError, RuntimeError):
            pass

        self.update_selection_summary()
        self.update_expander_labels()
        self.on_refresh_preview_devices(None)
        self.update_controls()
        self.Maximize(True)
        self.Centre()
        self.home_button.SetFocus()
        self.Bind(wx.EVT_CLOSE, self.on_close)

        # init.py aplica seu tema depois de construir esta janela. Este callback
        # restaura a pintura nativa dos CheckBox e dos expansores apos esse tema.
        wx.CallAfter(self.restore_native_selection_appearance)

    # --------------------------------------------------------
    # Grupos expansivos e caixas de selecao
    # --------------------------------------------------------
    def _make_expander(self, key, title, available_names, labels, target_dict, defaults, expanded=False):
        pane = wx.CollapsiblePane(
            self.sections_panel,
            label=title,
            style=wx.CP_DEFAULT_STYLE,
        )
        pane.SetName(f"Grupo expansivel: {title}. Use Espaco ou Enter para expandir ou recolher.")
        pane.Bind(wx.EVT_COLLAPSIBLEPANE_CHANGED, self.on_expander_changed)
        self.expander_controls.append(pane)
        self.expander_by_key[key] = pane
        self.expander_base_titles[key] = title

        contents = pane.GetPane()
        contents.SetName(f"Opcoes de selecao do grupo {title}")
        choices_sizer = wx.BoxSizer(wx.VERTICAL)
        added = 0
        for section_name in available_names:
            label = labels.get(section_name, section_name)
            checkbox = wx.CheckBox(contents, id=wx.ID_ANY, label=label, style=wx.CHK_2STATE)
            checkbox.SetName(f"Caixa de selecao: {label}")
            checkbox.SetToolTip(
                f"Marcar ou desmarcar {label}. Use a barra de espaco para alterar a selecao."
            )
            checkbox.SetValue(section_name in defaults)
            checkbox.Bind(
                wx.EVT_CHECKBOX,
                lambda event, group_key=key, name=section_name: self.on_section_choice(
                    event, group_key, name
                ),
            )
            target_dict[section_name] = checkbox
            self.selection_controls.append(checkbox)
            choices_sizer.Add(checkbox, 0, wx.ALL | wx.ALIGN_LEFT, 7)
            added += 1

        if not added:
            empty = wx.StaticText(contents, label="Nenhuma secao deste grupo foi encontrada no arquivo.")
            empty.SetName(f"Nenhuma opcao disponivel para {title}")
            choices_sizer.Add(empty, 0, wx.ALL, 8)

        contents.SetSizer(choices_sizer)
        contents.Layout()
        self.sections_sizer.Add(pane, 0, wx.EXPAND | wx.ALL, 4)
        pane.Collapse(not expanded)
        return pane

    def build_section_expanders(self):
        available = set(self.analysis.get("available_sections", set()))
        available_intro = [name for name in INTRO_ORDER if name in available]
        available_main = [name for name in MAIN_ORDER if name in available]
        available_fill = [name for name in SUPPORTED_FILL_ORDER if name in available]
        available_ending = [name for name in ENDING_ORDER if name in available]

        default_intro = []
        if available_intro:
            default_intro = ["Intro B"] if "Intro B" in available_intro else [available_intro[0]]
        default_main_a = []
        if available_main:
            default_main_a = ["Main A"] if "Main A" in available_main else [available_main[0]]
        default_main_b = []
        if len(available_main) > 1:
            preferred_b = "Main B" if "Main B" in available_main else None
            if preferred_b and preferred_b not in default_main_a:
                default_main_b = [preferred_b]
            else:
                default_main_b = [name for name in available_main if name not in default_main_a][:1]
        default_ending = []
        if available_ending:
            default_ending = ["Ending B"] if "Ending B" in available_ending else [available_ending[0]]

        fill_a_default = []
        fill_b_default = []
        if default_main_a:
            candidate = corresponding_fill_for_main(default_main_a[0])
            if candidate in available_fill:
                fill_a_default = [candidate]
        if default_main_b:
            candidate = corresponding_fill_for_main(default_main_b[0])
            if candidate in available_fill:
                fill_b_default = [candidate]

        self._make_expander(
            "intro", "INTRODUCAO - opcional; escolha uma", available_intro,
            {"Intro A": "Intro A", "Intro B": "Intro B", "Intro C": "Intro C"},
            self.intro_checks, default_intro, expanded=True,
        )
        self._make_expander(
            "main_a", "MAIN A DO E483 - escolha um padrao de origem", available_main,
            {name: f"Usar {name} do arquivo como Main A" for name in available_main},
            self.main_a_checks, default_main_a, expanded=True,
        )
        self._make_expander(
            "main_b", "MAIN B DO E483 - escolha outro padrao de origem", available_main,
            {name: f"Usar {name} do arquivo como Main B" for name in available_main},
            self.main_b_checks, default_main_b, expanded=True,
        )
        self._make_expander(
            "ending", "FINALIZACAO - opcional; escolha uma", available_ending,
            {"Ending A": "Ending A", "Ending B": "Ending B", "Ending C": "Ending C"},
            self.ending_checks, default_ending, expanded=False,
        )
        self._make_expander(
            "fill_a", "VIRADA A - padrao associado ao Main A; opcional", available_fill,
            {name: name for name in available_fill},
            self.fill_a_checks, fill_a_default, expanded=False,
        )
        self._make_expander(
            "fill_b", "VIRADA B - padrao associado ao Main B; opcional", available_fill,
            {name: name for name in available_fill},
            self.fill_b_checks, fill_b_default, expanded=False,
        )

        unsupported = sorted(available - SUPPORTED_SECTIONS, key=lambda item: item.casefold())
        if unsupported:
            note = wx.StaticText(
                self.sections_panel,
                label=(
                    "Outras secoes encontradas, mas ainda nao selecionaveis nesta versao: "
                    + ", ".join(unsupported)
                ),
            )
            note.SetName("Secoes identificadas que ainda nao sao utilizadas pelo conversor")
            note.Wrap(980)
            self.sections_sizer.Add(note, 0, wx.ALL, 8)

        self.sections_sizer.Layout()
        self.sections_panel.Layout()
        self.sections_panel.FitInside()

    def on_expander_changed(self, event):
        self.sections_sizer.Layout()
        self.sections_panel.Layout()
        self.sections_panel.FitInside()
        event.Skip()

    def restore_native_selection_appearance(self):
        """Remove cores forçadas dos controles cujo desenho deve permanecer nativo."""
        if self.closing:
            return
        for control in self.selection_controls + self.expander_controls:
            try:
                control.SetBackgroundColour(wx.NullColour)
                control.SetForegroundColour(wx.NullColour)
                control.Refresh()
            except (AttributeError, RuntimeError):
                pass

    # --------------------------------------------------------
    # Selecao e resumo
    # --------------------------------------------------------
    def _selected_in(self, controls):
        return next((name for name, control in controls.items() if control.GetValue()), None)

    def _set_exclusive(self, controls, selected_name):
        for name, control in controls.items():
            control.SetValue(name == selected_name)

    def on_section_choice(self, event, group_key, selected_name):
        maps = {
            "intro": self.intro_checks,
            "main_a": self.main_a_checks,
            "main_b": self.main_b_checks,
            "ending": self.ending_checks,
            "fill_a": self.fill_a_checks,
            "fill_b": self.fill_b_checks,
        }
        group = maps[group_key]
        clicked = group[selected_name]

        if clicked.GetValue():
            other_group = None
            other_label = None
            if group_key == "main_a":
                other_group, other_label = self.main_b_checks, "Main B"
            elif group_key == "main_b":
                other_group, other_label = self.main_a_checks, "Main A"
            elif group_key == "fill_a":
                other_group, other_label = self.fill_b_checks, "Virada B"
            elif group_key == "fill_b":
                other_group, other_label = self.fill_a_checks, "Virada A"

            if other_group is not None and other_group.get(selected_name) is not None:
                if other_group[selected_name].GetValue():
                    clicked.SetValue(False)
                    self.status.SetLabel(
                        f"{selected_name} ja esta selecionada para {other_label}. Escolha um padrao diferente."
                    )
                    self.SetStatusText("Selecao repetida impedida.")
                    self.update_selection_summary()
                    self.update_expander_labels()
                    self.update_controls()
                    event.Skip()
                    return

            self._set_exclusive(group, selected_name)
        else:
            if group_key == "main_a":
                # Main A de destino e obrigatorio para criar um estilo E483.
                clicked.SetValue(True)
            # Os outros grupos podem ficar sem selecao.

        self.update_selection_summary()
        self.update_expander_labels()
        self.update_controls()
        event.Skip()

    def _sync_fill_default(self, slot, main_name):
        """Ao trocar a variacao de origem, sugere a virada de mesma letra, se existir."""
        controls = self.fill_a_checks if slot == "A" else self.fill_b_checks
        candidate = corresponding_fill_for_main(main_name)
        if candidate in controls:
            self._set_exclusive(controls, candidate)
        else:
            self._set_exclusive(controls, None)

    def get_selected_intro(self):
        return self._selected_in(self.intro_checks)

    def get_selected_main_a(self):
        return self._selected_in(self.main_a_checks)

    def get_selected_main_b(self):
        return self._selected_in(self.main_b_checks)

    def get_selected_main(self):
        names = []
        main_a = self.get_selected_main_a()
        main_b = self.get_selected_main_b()
        if main_a:
            names.append(main_a)
        if main_b:
            names.append(main_b)
        return names

    def get_selected_fill_a(self):
        return self._selected_in(self.fill_a_checks)

    def get_selected_fill_b(self):
        return self._selected_in(self.fill_b_checks)

    def get_selected_fills(self):
        return [name for name in (self.get_selected_fill_a(), self.get_selected_fill_b()) if name]

    def get_selected_ending(self):
        return self._selected_in(self.ending_checks)

    def update_expander_labels(self):
        values = {
            "intro": ("Introducao", self.get_selected_intro()),
            "main_a": ("Main A", self.get_selected_main_a()),
            "main_b": ("Main B", self.get_selected_main_b()),
            "ending": ("Finalizacao", self.get_selected_ending()),
            "fill_a": ("Virada A", self.get_selected_fill_a()),
            "fill_b": ("Virada B", self.get_selected_fill_b()),
        }
        for key, (label, value) in values.items():
            pane = self.expander_by_key.get(key)
            if pane is None:
                continue
            suffix = value if value else "nenhuma selecionada"
            pane.SetLabel(f"{self.expander_base_titles[key]} - atual: {suffix}")

    def update_selection_summary(self):
        intro = self.get_selected_intro()
        main_a = self.get_selected_main_a()
        main_b = self.get_selected_main_b()
        fill_a = self.get_selected_fill_a()
        fill_b = self.get_selected_fill_b()
        ending = self.get_selected_ending()

        lines = [
            "Introducao: " + (intro + " selecionada" if intro else "nenhuma (opcional)"),
            "Main A do PSR-E483: " + (main_a + " do arquivo" if main_a else "nenhum padrao selecionado"),
            "Virada A: " + (fill_a + " do arquivo" if fill_a else "nenhuma (opcional)"),
            "Main B do PSR-E483: " + (main_b + " do arquivo" if main_b else "nenhuma (opcional)"),
            "Virada B: " + (fill_b + " do arquivo" if fill_b else "nenhuma (opcional)"),
            "Finalizacao: " + (ending + " selecionada" if ending else "nenhuma (opcional)"),
        ]
        self.selection_details.SetValue("\n".join(lines))

    def update_controls(self):
        has_source = self.source_path is not None and self.source_path.exists()
        compatible = bool(self.analysis.get("convertible", False))
        main_a = bool(self.get_selected_main_a())
        running = self.preview_is_running()
        self.convert_button.Enable(has_source and compatible and main_a and not running)

        preview_ready = self.preview_analysis is not None and preview_player is not None
        has_device = bool(self.preview_devices) and self.preview_device_choice.GetSelection() != wx.NOT_FOUND
        self.start_stop_button.Enable(preview_ready and (running or (main_a and has_device)))
        self.start_stop_button.SetLabel("STOP" if running else "START")
        self.start_stop_button.SetName("Parar a previa" if running else "Iniciar a previa")
        if not running:
            if self.get_selected_intro():
                self.intro_ending_button.SetLabel("INTRO: ARMADA" if self.preview_intro_armed else "INTRO: DESATIVADA")
            else:
                self.intro_ending_button.SetLabel("INTRO / FINALIZACAO")
        self.intro_ending_button.Enable(
            preview_ready and (bool(self.get_selected_ending()) if running else bool(self.get_selected_intro()))
        )
        self.main_a_preview_button.Enable(preview_ready and bool(main_a))
        self.main_b_preview_button.Enable(preview_ready and bool(self.get_selected_main_b()))
        self.preview_device_choice.Enable(preview_ready and not running and bool(self.preview_devices))
        self.preview_profile_choice.Enable(preview_ready and not running)
        self.preview_refresh_button.Enable(preview_ready and not running)
        self.preview_bpm_spin.Enable(preview_ready and not running)
        self.volume_spin.Enable(not running)
        self.remap_check.Enable(not running)
        for control in self.selection_controls:
            control.Enable(not running)
        for pane in self.expander_controls:
            pane.Enable(not running)
        # Uma virada B so pode ser usada quando existe um padrao de origem para Main B.
        has_main_b = bool(self.get_selected_main_b())
        for control in self.fill_b_checks.values():
            control.Enable(not running and has_main_b)
        if not preview_ready:
            self.preview_status.SetLabel(
                "Previa indisponivel: " + (self.preview_error or "o modulo reproduzir.py nao esta disponivel.")
            )
        elif not self.preview_devices:
            self.preview_status.SetLabel("Nenhuma saida MIDI detectada. Instale ou habilite uma saida MIDI do Windows.")

    # --------------------------------------------------------
    # Analise do arquivo
    # --------------------------------------------------------
    def format_voice_compatibility(self):
        """Lista timbres que o mapeador compartilhado precisara substituir."""
        try:
            events = self.analysis.get("events", []) if isinstance(self.analysis, dict) else []
            inventory = extract_style_track_inventory(events, style_format="SFF1")
            changed = [item for item in inventory if item.get("default_changed")]
            if not changed:
                return "Nenhum timbre incompatível identificado na analise atual. Os timbres reconhecidos serao preservados."
            lines = [f"{len(changed)} trilha(s) com substituicao automatica prevista:"]
            for item in changed:
                lines.append(
                    f"{item['part_name']} (canal {item['channel']}): {item['source_name']} "
                    f"[MSB {item['source_msb']}, LSB {item['source_lsb']}, PC {item['source_program']}] "
                    f"-> {item['default_name']} [MSB {item['default_msb']}, LSB {item['default_lsb']}, PC {item['default_program']}]"
                )
            return "\n".join(lines)
        except Exception as error:
            return f"Nao foi possivel montar a previa de compatibilidade: {error}"

    def format_details(self, analysis):
        lines = [
            f"Situacao: {analysis.get('status', 'Nao analisada')}",
            f"Formato: {analysis.get('version', 'Desconhecido')}",
            "Secoes encontradas: " + (", ".join(analysis.get("sections", [])) or "Nenhuma"),
            f"Variacoes Main disponiveis: {', '.join(analysis.get('available_main', [])) or 'Nenhuma'}",
            "Introducoes disponiveis: " + (", ".join(analysis.get("available_intro", [])) or "Nenhuma"),
            "Finalizacoes disponiveis: " + (", ".join(analysis.get("available_ending", [])) or "Nenhuma"),
            "Viradas disponiveis: " + (", ".join(analysis.get("available_fill", [])) or "Nenhuma"),
            f"Eventos CC7 nos canais 9 a 16: {analysis.get('volume_events', 0)}",
            "",
            "TIMBRES IDENTIFICADOS:",
        ]
        assignments = analysis.get("voice_assignments", [])
        if assignments:
            for channel, msb, lsb, program in assignments:
                resolution = resolve_e483_voice(msb, lsb, program, channel)
                if resolution["changed"]:
                    bank_status = (
                        f"sera ajustado para MSB {resolution['target_msb']}, "
                        f"LSB {resolution['target_lsb']} ({resolution['family']})"
                    )
                else:
                    bank_status = "banco reconhecido; sera preservado"
                lines.append(
                    f"Canal {channel}: MSB {msb}, LSB {lsb}, Program Change {program} - {bank_status}"
                )
        else:
            lines.append("Nenhum instrumento identificado.")

        reasons = analysis.get("reasons", [])
        warnings = analysis.get("warnings", [])
        if reasons:
            lines.extend(["", "PROBLEMAS IDENTIFICADOS:"])
            lines.extend("- " + reason for reason in reasons)
        if warnings:
            lines.extend(["", "AVISOS:"])
            lines.extend("- " + warning for warning in warnings)
        return "\n".join(lines)

    def get_preview_profile(self):
        return "psr_e483" if self.preview_profile_choice.GetSelection() == 1 else "windows_gm"

    def on_preview_profile_choice(self, event):
        self.preview_profile_user_selected = True
        profile_name = "Yamaha PSR-E483" if self.get_preview_profile() == "psr_e483" else "Windows GM"
        self.preview_status.SetLabel(f"Perfil de timbres da previa: {profile_name}.")
        event.Skip()

    def _auto_preview_profile_from_device(self):
        if self.preview_profile_user_selected:
            return
        selection = self.preview_device_choice.GetSelection()
        if selection == wx.NOT_FOUND or selection >= len(self.preview_devices):
            return
        device_name = self.preview_devices[selection][1].casefold()
        yamaha_device = any(
            token in device_name
            for token in ("psr-e483", "digital keyboard", "yamaha")
        )
        self.preview_profile_choice.SetSelection(1 if yamaha_device else 0)

    def on_preview_device_changed(self, event):
        self._auto_preview_profile_from_device()
        event.Skip()

    # --------------------------------------------------------
    # Saida MIDI e previa de execucao
    # --------------------------------------------------------
    def on_refresh_preview_devices(self, event):
        if preview_player is None:
            self.preview_devices = []
            self.preview_device_choice.Clear()
            self.preview_device_choice.Append("Modulo de reproducao indisponivel")
            self.preview_device_choice.SetSelection(0)
            self.preview_device_choice.Disable()
            return

        current_id = self.preview_device_id
        try:
            self.preview_devices = preview_player.WindowsMidiOutput.enumerate_devices()
        except Exception as error:
            self.preview_devices = []
            self.preview_error = str(error)
            self.preview_device_choice.Clear()
            self.preview_device_choice.Append("Saida MIDI indisponivel")
            self.preview_device_choice.SetSelection(0)
            self.preview_device_choice.Disable()
            self.preview_status.SetLabel(f"Nao foi possivel consultar as saidas MIDI: {error}")
            self.update_controls()
            return

        self.preview_device_choice.Clear()
        if not self.preview_devices:
            self.preview_device_choice.Append("Nenhuma saida MIDI encontrada")
            self.preview_device_choice.SetSelection(0)
            self.preview_device_choice.Disable()
        else:
            for device_id, name in self.preview_devices:
                self.preview_device_choice.Append(f"{device_id} - {name}")
            selected = 0
            for index, (device_id, _name) in enumerate(self.preview_devices):
                if device_id == current_id:
                    selected = index
                    break
            self.preview_device_choice.SetSelection(selected)
            self._auto_preview_profile_from_device()
        if hasattr(self, "preview_status"):
            self.preview_status.SetLabel(f"Saidas MIDI encontradas: {len(self.preview_devices)}.")
        self.update_controls()

    def ensure_preview_output(self):
        selection = self.preview_device_choice.GetSelection()
        if selection == wx.NOT_FOUND or selection >= len(self.preview_devices):
            raise RuntimeError("Selecione uma saida MIDI disponivel para a previa.")
        device_id, _name = self.preview_devices[selection]
        if self.preview_output is not None and self.preview_device_id == device_id:
            return
        self.close_preview_output()
        self.preview_output = preview_player.WindowsMidiOutput(device_id)
        self.preview_device_id = device_id

    def close_preview_output(self):
        output = self.preview_output
        self.preview_output = None
        self.preview_device_id = None
        if output is not None:
            try:
                output.close()
            except Exception:
                pass

    def preview_is_running(self):
        return self.preview_thread is not None and self.preview_thread.is_alive()

    def _build_preview_plans(self):
        if self.preview_analysis is None or preview_player is None:
            raise RuntimeError(self.preview_error or "Analise para previa indisponivel.")
        bpm = self.preview_bpm_spin.GetValue()
        profile = self.get_preview_profile()
        remap_voices = self.remap_check.GetValue()
        reduction_percent = self.volume_spin.GetValue()
        def make_plan(section_name):
            return preview_player.build_playback_plan(
                self.preview_analysis, section_name, bpm,
                profile=profile,
                remap_voices=remap_voices,
                reduction_percent=reduction_percent,
                voice_overrides=self.track_adjustments.get("voice_overrides", {}),
                channel_volumes=self.track_adjustments.get("channel_volumes", {}),
            )

        main_a = self.get_selected_main_a()
        main_b = self.get_selected_main_b()
        if not main_a:
            raise RuntimeError("Escolha um padrao de origem para Main A.")

        plans = {
            "intro": None,
            "ending": None,
            "mains": {"A": make_plan(main_a)},
            "fills": {},
            "source_names": {"A": main_a},
        }
        if main_b:
            plans["mains"]["B"] = make_plan(main_b)
            plans["source_names"]["B"] = main_b
        intro = self.get_selected_intro()
        ending = self.get_selected_ending()
        fill_a = self.get_selected_fill_a()
        fill_b = self.get_selected_fill_b()
        if intro:
            plans["intro"] = make_plan(intro)
        if ending:
            plans["ending"] = make_plan(ending)
        if fill_a:
            plans["fills"]["A"] = make_plan(fill_a)
        if fill_b and main_b:
            plans["fills"]["B"] = make_plan(fill_b)
        return plans

    def on_preview_intro_ending(self, event):
        if self.preview_is_running():
            if not self.get_selected_ending():
                self.preview_status.SetLabel("Nao ha finalizacao selecionada para encerrar a previa.")
                return
            with self.preview_lock:
                self.preview_ending_requested = True
            self.intro_ending_button.SetLabel("FINALIZACAO SOLICITADA")
            self.preview_status.SetLabel("Finalizacao solicitada. Ela sera executada ao terminar o ciclo Main atual.")
            return

        if not self.get_selected_intro():
            self.preview_status.SetLabel("Nenhuma introducao selecionada. Escolha uma no grupo expansivel Introducao.")
            return
        self.preview_intro_armed = not self.preview_intro_armed
        state = "armada" if self.preview_intro_armed else "desativada"
        self.preview_status.SetLabel(f"Introducao {state} para a proxima reproducao.")
        self.intro_ending_button.SetLabel("INTRO: ARMADA" if self.preview_intro_armed else "INTRO: DESATIVADA")

    def on_preview_main(self, event, slot):
        source_name = self.get_selected_main_a() if slot == "A" else self.get_selected_main_b()
        if not source_name:
            self.preview_status.SetLabel(f"Nao ha padrao configurado para Main {slot}.")
            return

        if self.preview_is_running():
            with self.preview_lock:
                self.preview_request_target = slot
                self.preview_request_id += 1
            self.preview_status.SetLabel(
                f"Troca para Main {slot} solicitada. Sera aplicada ao final do ciclo atual, "
                "com a virada selecionada para esse destino, quando houver."
            )
        else:
            self.preview_start_slot = slot
            self.preview_status.SetLabel(f"Main {slot} selecionado como variacao inicial da previa.")

    def on_preview_start_stop(self, event):
        if self.preview_is_running():
            if self.preview_stop_event is not None:
                self.preview_stop_event.set()
            self.start_stop_button.Disable()
            self.preview_status.SetLabel("Solicitando parada da previa...")
            return
        self.start_preview()

    def start_preview(self):
        try:
            plans = self._build_preview_plans()
            self.ensure_preview_output()
        except Exception as error:
            wx.MessageBox(str(error), "Nao foi possivel iniciar a previa", wx.OK | wx.ICON_WARNING, self)
            self.preview_status.SetLabel(f"Previa nao iniciada: {error}")
            return

        with self.preview_lock:
            self.preview_request_target = self.preview_start_slot
            self.preview_request_id = 0
            self.preview_ending_requested = False

        self.preview_token += 1
        token = self.preview_token
        self.preview_stop_event = threading.Event()
        intro_armed = bool(self.preview_intro_armed and plans["intro"] is not None)
        self.preview_thread = threading.Thread(
            target=self.preview_worker,
            args=(plans, intro_armed, self.preview_start_slot, self.preview_stop_event, token),
            daemon=True,
            name="YamahaSTYConverterPreview",
        )
        self.preview_thread.start()
        start_name = plans["source_names"].get(self.preview_start_slot, "Main A")
        if intro_armed:
            self.preview_status.SetLabel(f"Previa iniciada com {plans['intro']['section']} e seguira para Main {self.preview_start_slot} ({start_name}).")
        else:
            self.preview_status.SetLabel(f"Previa iniciada em Main {self.preview_start_slot} ({start_name}).")
        self.update_controls()

    def _read_preview_command(self):
        with self.preview_lock:
            return (
                self.preview_request_target,
                self.preview_request_id,
                self.preview_ending_requested,
            )

    def _play_preview_plan_worker(self, plan, stop_event, token, status_text):
        if plan is None or stop_event.is_set():
            return not stop_event.is_set()
        wx.CallAfter(self.set_preview_worker_status, token, status_text)
        output = self.preview_output
        if output is None:
            raise RuntimeError("A saida MIDI foi fechada durante a previa.")

        output.all_notes_off()
        for message in plan["prefix"]:
            if stop_event.is_set():
                return False
            output.send(message)

        start_time = time.monotonic()
        for event_time, message in plan["events"]:
            wait_time = start_time + event_time - time.monotonic()
            if wait_time > 0 and stop_event.wait(wait_time):
                return False
            if stop_event.is_set():
                return False
            output.send(message)

        remaining = start_time + plan["duration"] - time.monotonic()
        if remaining > 0 and stop_event.wait(remaining):
            return False
        output.all_notes_off()
        return not stop_event.is_set()

    def preview_worker(self, plans, intro_armed, initial_slot, stop_event, token):
        error_text = None
        try:
            if intro_armed:
                intro_name = plans["intro"]["section"]
                if not self._play_preview_plan_worker(
                    plans["intro"], stop_event, token, f"Tocando introducao: {intro_name}."
                ):
                    return

            _target, last_request_id, ending_requested = self._read_preview_command()
            current_slot = _target if _target in plans["mains"] else initial_slot
            if ending_requested:
                if plans["ending"]:
                    self._play_preview_plan_worker(
                        plans["ending"], stop_event, token,
                        f"Tocando finalizacao: {plans['ending']['section']}."
                    )
                return

            while not stop_event.is_set():
                desired_slot, request_id, ending_requested = self._read_preview_command()
                if ending_requested:
                    if plans["ending"]:
                        self._play_preview_plan_worker(
                            plans["ending"], stop_event, token,
                            f"Tocando finalizacao: {plans['ending']['section']}."
                        )
                    break

                if request_id != last_request_id:
                    fill_plan = plans["fills"].get(desired_slot)
                    if fill_plan:
                        if not self._play_preview_plan_worker(
                            fill_plan, stop_event, token,
                            f"Tocando virada de destino Main {desired_slot}: {fill_plan['section']}."
                        ):
                            break
                    current_slot = desired_slot
                    last_request_id = request_id
                    continue

                main_plan = plans["mains"].get(current_slot)
                if main_plan is None:
                    raise RuntimeError(f"Nao existe padrao configurado para Main {current_slot}.")
                source_name = plans["source_names"].get(current_slot, main_plan["section"])
                completed = self._play_preview_plan_worker(
                    main_plan, stop_event, token,
                    f"Tocando Main {current_slot} - padrao de origem {source_name}, em loop."
                )
                if not completed:
                    break

        except Exception as error:
            error_text = str(error)
        finally:
            try:
                if self.preview_output is not None:
                    self.preview_output.all_notes_off()
            except Exception:
                pass
            if not self.closing:
                wx.CallAfter(self.preview_finished, error_text, token)

    def set_preview_worker_status(self, token, message):
        if not self.closing and token == self.preview_token:
            self.preview_status.SetLabel(message)
            self.SetStatusText(message)

    def preview_finished(self, error_text, token):
        if self.closing or token != self.preview_token:
            return
        self.preview_thread = None
        self.preview_stop_event = None
        with self.preview_lock:
            self.preview_ending_requested = False
        if error_text:
            self.preview_status.SetLabel(f"Erro na previa MIDI: {error_text}")
            self.SetStatusText("Erro na previa MIDI.")
            wx.MessageBox(error_text, "Erro na previa MIDI", wx.OK | wx.ICON_ERROR, self)
        else:
            self.preview_status.SetLabel("Previa finalizada ou interrompida. Os controles continuam disponiveis.")
            self.SetStatusText("Previa finalizada.")
        self.update_controls()

    def stop_preview_for_navigation(self):
        if self.preview_stop_event is not None:
            self.preview_stop_event.set()
        thread = self.preview_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
            if thread.is_alive():
                wx.MessageBox(
                    "A previa MIDI ainda esta sendo encerrada. Tente a navegacao novamente.",
                    "Aguardando parada do MIDI",
                    wx.OK | wx.ICON_INFORMATION,
                    self,
                )
                return False
        self.preview_thread = None
        self.preview_stop_event = None
        if self.preview_output is not None:
            try:
                self.preview_output.all_notes_off()
            except Exception:
                pass
            self.close_preview_output()
        return True

    # --------------------------------------------------------
    # Conversao do arquivo selecionado
    # --------------------------------------------------------
    def unique_destination(self, path):
        if not path.exists():
            return path
        number = 2
        while True:
            candidate = path.with_name(f"{path.stem}_{number}{path.suffix}")
            if not candidate.exists():
                return candidate
            number += 1

    def on_convert(self, event):
        if self.preview_is_running():
            wx.MessageBox("Pare a previa antes de converter o arquivo.", "Previa em andamento", wx.OK | wx.ICON_INFORMATION, self)
            return
        if not self.source_path or not self.source_path.exists():
            wx.MessageBox(
                "Nenhum arquivo STY valido foi recebido da tela inicial.",
                "Arquivo nao encontrado",
                wx.OK | wx.ICON_WARNING,
                self,
            )
            return

        selected_intro = self.get_selected_intro()
        selected_main_a = self.get_selected_main_a()
        selected_main_b = self.get_selected_main_b()
        selected_main = [name for name in (selected_main_a, selected_main_b) if name]
        selected_fill_a = self.get_selected_fill_a()
        selected_fill_b = self.get_selected_fill_b() if selected_main_b else None
        selected_ending = self.get_selected_ending()
        reduction = self.volume_spin.GetValue()

        if not selected_main_a:
            wx.MessageBox(
                "Selecione um padrao de origem no grupo Main A do E483.",
                "Main A obrigatorio",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        if selected_fill_b and not selected_main_b:
            wx.MessageBox(
                "Selecione um padrao de origem para Main B antes de escolher a Virada B.",
                "Main B necessario",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return

        output_root = self.source_path.parent / OUTPUT_FOLDER_NAME
        default_filename = f"{self.source_path.stem}_E483.sty"

        mapping_lines = [
            "Introducao: " + (selected_intro or "Nenhuma"),
            f"Main A do E483: {selected_main_a}",
            "Virada A: " + (selected_fill_a or "Nenhuma"),
        ]
        if selected_main_b:
            mapping_lines.extend([
                f"Main B do E483: {selected_main_b}",
                "Virada B: " + (selected_fill_b or "Nenhuma"),
            ])
        mapping_lines.append("Finalizacao: " + (selected_ending or "Nenhuma"))
        compatibility = self.format_voice_compatibility()
        confirmation = (
            f"Arquivo de origem: {self.source_path.name}\n\n"
            + "\n".join(mapping_lines)
            + f"\n\nReducao de volume CC7: {reduction}%"
            + "\n\n" + compatibility
            + "\n\nConfira as informacoes, escolha o nome do arquivo e confirme."
        )
        dialog = ConversionConfirmDialog(
            self, "Confirmar conversao", confirmation, default_filename, output_root
        )
        try:
            if dialog.ShowModal() != wx.ID_OK:
                return
            output_name = dialog.get_filename()
        finally:
            dialog.Destroy()
        destination = self.unique_destination(output_root / output_name)

        self.convert_button.Disable()
        self.status.SetLabel("Convertendo o arquivo STY. Aguarde a conclusao.")
        self.SetStatusText("Conversao em andamento.")
        wx.YieldIfNeeded()

        try:
            result = convert_one_file(
                self.source_path,
                destination,
                selected_main_sections=selected_main,
                selected_fill_sections=[],
                selected_fill_a=selected_fill_a,
                selected_fill_b=selected_fill_b,
                selected_intro=selected_intro,
                selected_ending=selected_ending,
                reduction_percent=reduction,
                remap_unknown_voices=self.remap_check.GetValue(),
                track_adjustments=self.track_adjustments,
            )

            output_root.mkdir(parents=True, exist_ok=True)
            report_path = output_root / "Relatorio_conversao.txt"
            report_lines = [
                "RELATORIO DE CONVERSAO STY SFF1 PARA PSR-E483",
                f"Arquivo de origem: {self.source_path}",
                f"Arquivo convertido: {result['destination']}",
                f"Reducao CC7 aplicada: {reduction}%",
                "Secoes de destino: " + ", ".join(result["selected_sections"]),
                "Mapeamento Main: " + "; ".join(
                    f"{destination_name} recebeu {source_name}"
                    for destination_name, source_name in result["main_mapping"].items()
                ),
                "Mapeamento de viradas: " + (
                    "; ".join(f"{destination_name} recebeu {source_name}" for destination_name, source_name in result["fill_mapping"].items())
                    if result["fill_mapping"] else "Nenhuma virada selecionada"
                ),
                f"Eventos CC7 alterados: {result['volume_events_changed']}",
            ]
            if result["volume_by_channel"]:
                report_lines.append(
                    "CC7 alterados por canal: "
                    + ", ".join(
                        f"{channel}={count}"
                        for channel, count in sorted(result["volume_by_channel"].items())
                    )
                )
            manual_voice_overrides = self.track_adjustments.get("voice_overrides", {})
            if manual_voice_overrides:
                report_lines.append("TIMBRES ESCOLHIDOS MANUALMENTE NA TELA AJUSTA TIMBRES:")
                for channel, choice in sorted(manual_voice_overrides.items(), key=lambda pair: int(pair[0])):
                    report_lines.append(
                        f"Canal {channel}: {choice.get('name', 'Timbre manual')} "
                        f"(MSB {choice.get('msb', 0)}, LSB {choice.get('lsb', 0)}, "
                        f"PC MIDI {choice.get('program', 0)})."
                    )
            manual_volumes = self.track_adjustments.get("channel_volumes", {})
            if manual_volumes:
                report_lines.append("VOLUMES INDIVIDUAIS CC7:")
                for channel, setting in sorted(manual_volumes.items(), key=lambda pair: int(pair[0])):
                    if isinstance(setting, dict):
                        base = setting.get("base_cc7", 100)
                        target = setting.get("target_cc7", setting.get("target", base))
                    else:
                        base, target = 100, setting
                    report_lines.append(f"Canal {channel}: CC7 original {base} -> ajustado {target}.")
            if result["remapped"]:
                report_lines.append("TIMBRES INCOMPATIVEIS AJUSTADOS INDIVIDUALMENTE:")
                for item in result["remapped"]:
                    report_lines.append(
                        f"{item.get('part_name', 'Parte nao identificada')} - Canal {item['channel']}: "
                        f"{item.get('source_name', item['family'])} "
                        f"(MSB {item['source_msb']}/LSB {item['source_lsb']}/PC {item['program']}) "
                        f"-> {item.get('target_name', 'Timbre substituto')} "
                        f"(MSB {item['target_msb']}/LSB {item['target_lsb']}/PC {item['target_program']}). "
                        f"Motivo: {item.get('method', 'incompatibilidade de banco/timbre')}"
                    )
            report_path.write_text("\n".join(report_lines), encoding="utf-8")
            if hasattr(self, "details"):
                self.details.SetValue("\n".join(report_lines))
            if result["remapped"]:
                compatibility_lines = ["SUBSTITUICOES REALIZADAS NESTA CONVERSAO:"]
                for item in result["remapped"]:
                    compatibility_lines.append(
                        f"{item.get('part_name', 'Parte nao identificada')} - Canal {item['channel']}: "
                        f"{item.get('source_name', item.get('family', 'Timbre original'))} -> "
                        f"{item.get('target_name', 'Timbre substituto')} ({item.get('method', 'incompatibilidade')})"
                    )
                self.compatibility_details.SetValue("\n".join(compatibility_lines))
            else:
                self.compatibility_details.SetValue(
                    "Nesta conversao, nenhum timbre precisou ser substituido automaticamente."
                )

            self.status.SetLabel(f"Conversao concluida: {result['destination'].name}")
            self.SetStatusText("Arquivo convertido com sucesso.")
            wx.MessageBox(
                "CONVERSAO CONCLUIDA COM SUCESSO\n\n"
                f"Arquivo criado:\n{result['destination']}\n\n"
                f"Reducao CC7: {reduction}%\n"
                f"Eventos CC7 alterados: {result['volume_events_changed']}\n\n"
                f"Relatorio:\n{report_path}",
                "Conversao concluida",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
        except Exception as error:
            self.status.SetLabel(f"Falha na conversao: {error}")
            self.SetStatusText("Falha na conversao.")
            wx.MessageBox(
                str(error),
                "Nao foi possivel converter o arquivo",
                wx.OK | wx.ICON_ERROR,
                self,
            )
        finally:
            self.update_selection_summary()
            self.update_expander_labels()
            self.update_controls()

    # --------------------------------------------------------
    # Navegacao e encerramento
    # --------------------------------------------------------
    def _navigate(self, callback, destination_name):
        if self._navigating:
            return
        if callback is None:
            wx.MessageBox(
                f"A navegacao para {destination_name} nao foi configurada. Abra o conversor pela tela init.py.",
                "Navegacao indisponivel",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        if not self.stop_preview_for_navigation():
            return

        self._navigating = True
        self.home_button.Disable()
        self.player_button.Disable()
        self.Hide()
        wx.CallAfter(self._finish_navigation, callback)

    def _finish_navigation(self, callback):
        self.Destroy()
        callback()

    def on_go_home(self, event):
        self._navigate(self.on_home_callback, "HOME")

    def on_go_player(self, event):
        self._navigate(self.on_player_callback, "reprodutor")

    def on_close(self, event):
        self.closing = True
        if self.preview_stop_event is not None:
            self.preview_stop_event.set()
        thread = self.preview_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self.close_preview_output()
        event.Skip()


class ConverterApp(wx.App):
    def OnInit(self):
        if hasattr(self, "MSWEnableDarkMode"):
            try:
                self.MSWEnableDarkMode(getattr(wx.App, "DarkMode_Always", 1))
            except Exception:
                pass
        frame = ConverterFrame()
        frame.Show()
        apply_dark_theme(frame)
        return True


if __name__ == "__main__":
    app = ConverterApp(False)
    app.MainLoop()
