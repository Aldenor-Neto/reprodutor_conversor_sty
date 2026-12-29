# -*- coding: utf-8 -*-
"""
REPRODUTOR DE RITMOS YAMAHA STY - VERSAO 2.0 INTEGRADA

Novidade: navega para a tela Ajusta Timbres e aplica substituicoes e volumes individuais por canal.
Interface wxPython com tema escuro, integrada a tela inicial e projetada para teclado e NVDA.

Perfis de reproducao:
- Windows GM: mantem o mapeamento General MIDI e a normalizacao de bancos.
- Yamaha PSR-E483: preserva os canais Yamaha e os bancos reconhecidos; para bancos
  nao listados, ajusta somente o timbre correspondente para banco 0/0, mantendo
  o Program Change e a familia instrumental.

Recursos:
- Recebe o arquivo STY ja carregado e analisado pela tela inicial init.py.
- Identifica Intro, Main, Fill In, Break e Ending presentes no arquivo.
- Main A-D individuais tocam em loop; as demais secoes tocam uma vez.
- Permite mudar BPM e reduzir CC7 de 0% a 100% (padrao 50%), para aproximar
  a previa do volume do arquivo que sera convertido.
- Usa a saida MIDI selecionada no Windows; no perfil PSR-E483, o teclado atua
  como gerador de som pelos seus proprios alto-falantes.
- Nao altera o arquivo STY original.

Limitacoes:
- SFF2/SFF GE e encaminhado ao reprodutor/conversor experimental dedicado.
- Blocos de audio/amostras incorporados nao sao reproduzidos pelo motor MIDI.
- As regras CASM de transposicao de acordes ainda nao sao aplicadas integralmente;
  a previa reproduz as notas gravadas no estilo.
- O ajuste de bancos para o PSR-E483 e conservador: a verificacao utiliza os pares
  MSB/LSB cadastrados; banco melodico nao listado cai para 0/0, mantendo o PC.
  Nas baterias, procura um kit listado equivalente por PC ou usa Standard Kit 1.
  Isso preserva a familia instrumental, mas nao garante a mesma amostra/sonoridade.
- Mensagens SysEx sao ignoradas na previa.

Requisitos: Windows 10/11, Python 3.10 ou superior e wxPython.
Instalacao do wxPython: py -m pip install wxPython
Execucao integrada: py init.py
"""

from __future__ import annotations

import ctypes
import os
import struct
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import wx

from yamaha_timbres import (
    map_style_events_for_e483,
    apply_cc7_reduction,
    apply_voice_overrides,
    apply_channel_volume_adjustments,
)


# ============================================================
# CONFIGURACAO E NOMES DAS SECOES YAMAHA
# ============================================================

DEFAULT_TEMPO_US = 500_000  # 120 BPM

AUDIO_CHUNKS = {"AASM", "AFIL", "AWAV", "AUDI", "FNRC", "ASEG"}

SECTION_ALIASES = {
    # Introducoes I / II / III
    "introa": "Intro A", "introi": "Intro A", "intro1": "Intro A",
    "intro01": "Intro A", "i1": "Intro A",
    "introb": "Intro B", "introii": "Intro B", "intro2": "Intro B",
    "intro02": "Intro B", "i2": "Intro B",
    "introc": "Intro C", "introiii": "Intro C", "intro3": "Intro C",
    "intro03": "Intro C", "i3": "Intro C",

    # Variacoes principais A-D
    "maina": "Main A", "ma": "Main A",
    "mainb": "Main B", "mb": "Main B",
    "mainc": "Main C", "mc": "Main C",
    "maind": "Main D", "md": "Main D",

    # Viradas e break
    "fillinaa": "Fill In AA", "filla": "Fill In AA", "fa": "Fill In AA",
    "fillinbb": "Fill In BB", "fillb": "Fill In BB", "fb": "Fill In BB",
    "fillincc": "Fill In CC", "fillc": "Fill In CC", "fc": "Fill In CC",
    "fillindd": "Fill In DD", "filld": "Fill In DD", "fd": "Fill In DD",
    "fillinba": "Break", "break": "Break", "bk": "Break",

    # Finalizacoes I / II / III
    "endinga": "Ending A", "endingi": "Ending A", "ending1": "Ending A",
    "ending01": "Ending A", "e1": "Ending A",
    "endingb": "Ending B", "endingii": "Ending B", "ending2": "Ending B",
    "ending02": "Ending B", "e2": "Ending B",
    "endingc": "Ending C", "endingiii": "Ending C", "ending3": "Ending C",
    "ending03": "Ending C", "e3": "Ending C",
}

MAIN_SECTIONS = {"Main A", "Main B", "Main C", "Main D"}

SECTION_ORDER = [
    "Intro A", "Intro B", "Intro C",
    "Main A", "Main B", "Main C", "Main D",
    "Fill In AA", "Fill In BB", "Fill In CC", "Fill In DD", "Break",
    "Ending A", "Ending B", "Ending C",
]

SECTION_GROUPS = [
    ("INTRODUCOES", ["Intro A", "Intro B", "Intro C"]),
    ("VARIACOES PRINCIPAIS", ["Main A", "Main B", "Main C", "Main D"]),
    ("VIRADAS E BREAK", ["Fill In AA", "Fill In BB", "Fill In CC", "Fill In DD", "Break"]),
    ("FINALIZACOES", ["Ending A", "Ending B", "Ending C"]),
]

SECTION_LABELS = {
    "Intro A": "Introducao 1 (A)",
    "Intro B": "Introducao 2 (B)",
    "Intro C": "Introducao 3 (C)",
    "Main A": "Variacao principal A",
    "Main B": "Variacao principal B",
    "Main C": "Variacao principal C",
    "Main D": "Variacao principal D",
    "Fill In AA": "Virada AA",
    "Fill In BB": "Virada BB",
    "Fill In CC": "Virada CC",
    "Fill In DD": "Virada DD",
    "Break": "Break / pausa",
    "Ending A": "Finalizacao 1 (A)",
    "Ending B": "Finalizacao 2 (B)",
    "Ending C": "Finalizacao 3 (C)",
}

# Canais MIDI de origem, em numeracao Python (0 a 15), para canais GM.
# Os canais 9 e 10 do estilo Yamaha sao reunidos no canal 10 GM.
STYLE_CHANNEL_MAP = {
    8: 9,   # Rhythm 1 -> GM canal 10 (percussao)
    9: 9,   # Rhythm 2 -> GM canal 10 (percussao)
    10: 1,  # Bass -> GM canal 2
    11: 2,  # Chord 1 -> GM canal 3
    12: 3,  # Chord 2 -> GM canal 4
    13: 4,  # Pad -> GM canal 5
    14: 5,  # Phrase 1 -> GM canal 6
    15: 6,  # Phrase 2 -> GM canal 7
}


# ============================================================
# LEITURA DE BLOCOS E EVENTOS MIDI
# ============================================================

def read_u32(data: bytes, pos: int) -> int:
    if pos < 0 or pos + 4 > len(data):
        raise ValueError("Campo de tamanho incompleto no arquivo.")
    return int.from_bytes(data[pos:pos + 4], "big")


def decode_chunks(data: bytes) -> list[tuple[str, bytes]]:
    """Le os blocos Yamaha/MIDI no formato TAG + tamanho + conteudo."""
    chunks: list[tuple[str, bytes]] = []
    pos = 0
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("Foi encontrado um bloco incompleto no arquivo.")
        tag = data[pos:pos + 4].decode("ascii", errors="replace")
        size = read_u32(data, pos + 4)
        start = pos + 8
        end = start + size
        if end > len(data):
            raise ValueError(f"O tamanho declarado do bloco {tag} ultrapassa o arquivo.")
        chunks.append((tag, data[start:end]))
        pos = end
    return chunks


def read_vlq(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for _ in range(4):
        if pos >= len(data):
            raise ValueError("Evento MIDI incompleto ao ler o tempo VLQ.")
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not (byte & 0x80):
            return value, pos
    raise ValueError("Valor VLQ MIDI invalido: mais de quatro bytes.")


def parse_track(data: bytes) -> list[dict]:
    """Converte uma faixa MIDI em eventos com tempo absoluto em ticks."""
    events: list[dict] = []
    pos = 0
    absolute_tick = 0
    running_status: Optional[int] = None

    while pos < len(data):
        delta, pos = read_vlq(data, pos)
        absolute_tick += delta
        if pos >= len(data):
            raise ValueError("Faixa MIDI terminou durante a leitura de um evento.")

        first = data[pos]
        if first < 0x80:
            if running_status is None:
                raise ValueError("Running status MIDI encontrado sem status anterior.")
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
                    raise ValueError("Mensagem SysEx ultrapassa o final da faixa MIDI.")
                events.append({
                    "tick": absolute_tick,
                    "kind": "sysex",
                    "status": status,
                    "data": bytes(data[payload_pos:end]),
                })
                pos = end
                running_status = None
                continue
            elif status == 0xFF:
                if pos >= len(data):
                    raise ValueError("Evento Meta MIDI incompleto.")
                meta_type = data[pos]
                size, payload_pos = read_vlq(data, pos + 1)
                end = payload_pos + size
                if end > len(data):
                    raise ValueError("Conteudo de evento Meta ultrapassa o final da faixa.")
                events.append({
                    "tick": absolute_tick,
                    "kind": "meta",
                    "meta_type": meta_type,
                    "payload": bytes(data[payload_pos:end]),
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
                    raise ValueError(f"Status MIDI de sistema desconhecido: {status:02X}.")
                length = lengths[status]
                end = pos + length
                if end > len(data):
                    raise ValueError("Mensagem MIDI de sistema incompleta.")
                events.append({
                    "tick": absolute_tick,
                    "kind": "system",
                    "status": status,
                    "data": bytes(data[pos:end]),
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
        payload = bytes(data[data_pos:end])
        if any(value > 0x7F for value in payload):
            raise ValueError("Dado de mensagem MIDI de canal fora do intervalo 0-127.")
        events.append({
            "tick": absolute_tick,
            "kind": "channel",
            "status": status,
            "data": payload,
        })
        pos = end

    if not any(e["kind"] == "meta" and e["meta_type"] == 0x2F for e in events):
        raise ValueError("Marcador MIDI End of Track nao encontrado.")
    return events


def marker_text(event: dict) -> Optional[str]:
    if event.get("kind") != "meta" or event.get("meta_type") != 0x06:
        return None
    return event.get("payload", b"").decode("latin-1", errors="replace").strip("\x00 \t\r\n")


def canonical_section(value: str) -> Optional[str]:
    compact = "".join(ch for ch in value.strip("\x00 \t\r\n").lower() if ch.isalnum())
    if compact.startswith("s") and compact[1:] in SECTION_ALIASES:
        compact = compact[1:]
    return SECTION_ALIASES.get(compact)


def find_section_records(events: list[dict]) -> tuple[list[dict], set[str]]:
    records: list[dict] = []
    versions: set[str] = set()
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
# VALIDACAO DO CASM (MESMO PERFIL BASICO DO CONVERSOR V12)
# ============================================================

def inspect_casm(payload: bytes) -> dict:
    chunks = decode_chunks(payload)
    sections: set[str] = set()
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
                text = child_body.decode("latin-1", errors="replace").strip("\x00 \t\r\n")
                for item in text.replace(";", ",").split(","):
                    section = canonical_section(item)
                    if section:
                        sections.add(section)
            elif child_tag == "Ctab":
                ctab_count += 1
            elif child_tag == "Ctb2":
                ctb2_count += 1
        if not has_sdec:
            raise ValueError("Um bloco CSEG do CASM nao possui o identificador Sdec.")

    return {
        "sections": sections,
        "ctab_count": ctab_count,
        "ctb2_count": ctb2_count,
        "cseg_count": cseg_count,
        "valid": cseg_count > 0 and ctab_count > 0,
    }


def read_sty_file(path: Path) -> dict:
    """Le e valida um STY SFF1 simples, sem alterar o arquivo."""
    raw = path.read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        raise ValueError("Cabecalho MIDI MThd nao encontrado. O arquivo nao parece ser um STY MIDI reconhecivel.")

    header_length = read_u32(raw, 4)
    header_end = 8 + header_length
    if header_length < 6 or header_end > len(raw):
        raise ValueError("Cabecalho MIDI invalido ou incompleto.")

    midi_format, track_count, division = struct.unpack(">HHH", raw[8:14])
    if midi_format != 0:
        raise ValueError(f"Formato MIDI {midi_format} nao suportado. Esta versao precisa de formato 0.")
    if track_count != 1:
        raise ValueError(f"O arquivo declara {track_count} faixas MIDI. Esta versao precisa de exatamente uma faixa.")
    if division == 0 or (division & 0x8000):
        raise ValueError("Resolucao temporal MIDI invalida ou em formato SMPTE. Esperada divisao PPQN.")

    chunks = decode_chunks(raw[header_end:])
    tracks = [body for tag, body in chunks if tag == "MTrk"]
    if len(tracks) != 1:
        raise ValueError(f"Foram encontradas {len(tracks)} faixas MTrk; era esperada exatamente uma.")

    events = parse_track(tracks[0])
    records, versions = find_section_records(events)

    if "SFF2" in versions:
        raise ValueError("Este estilo esta marcado como SFF2/SFF GE. O reprodutor V1 trabalha apenas com SFF1.")
    if "SFF1" not in versions:
        raise ValueError("Marcador SFF1 nao encontrado na faixa MIDI. Nao e possivel confirmar o formato deste estilo.")

    audio_tags = [tag for tag, _ in chunks if tag.upper() in AUDIO_CHUNKS]
    if audio_tags:
        raise ValueError(
            "Este estilo contem blocos de audio/amostras (" + ", ".join(audio_tags) +
            "). A reproducao desses blocos sera tratada em uma fase posterior."
        )

    casm_payloads = [body for tag, body in chunks if tag == "CASM"]
    if len(casm_payloads) != 1:
        raise ValueError(f"Foi encontrado CASM ausente ou duplicado ({len(casm_payloads)} blocos).")

    casm_info = inspect_casm(casm_payloads[0])
    if not casm_info["valid"]:
        raise ValueError("Estrutura CASM/CSEG/Ctab invalida ou sem tabelas Ctab.")
    if casm_info["ctb2_count"]:
        raise ValueError("Este estilo usa tabelas Ctb2 no CASM, reservadas para uma fase posterior.")

    if not records:
        raise ValueError("Nenhum marcador de secao Yamaha foi encontrado na faixa MIDI.")

    names = [record["name"] for record in records]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError("Marcadores de secao duplicados: " + ", ".join(duplicates) + ".")

    available = set(names).intersection(casm_info["sections"])
    if not available:
        raise ValueError("As secoes encontradas na faixa MIDI nao correspondem as secoes declaradas no CASM.")

    missing_casm = sorted(set(names) - casm_info["sections"])
    missing_midi = sorted(casm_info["sections"] - set(names))

    eot_ticks = [
        event["tick"] for event in events
        if event["kind"] == "meta" and event["meta_type"] == 0x2F
    ]
    if not eot_ticks:
        raise ValueError("Marcador End of Track nao encontrado.")
    final_tick = max(eot_ticks)

    # O BPM de um MIDI e registrado no evento Meta Set Tempo (0x51),
    # cujo valor representa microssegundos por seminima. Captura o primeiro
    # andamento valido encontrado no arquivo. Se nao existir, assume 120 BPM.
    first_tempo = None
    for event in events:
        if (
            event["kind"] == "meta"
            and event["meta_type"] == 0x51
            and len(event["payload"]) == 3
        ):
            tempo = int.from_bytes(event["payload"], "big")
            if tempo > 0:
                first_tempo = tempo
                break

    tempo_found = first_tempo is not None
    if first_tempo is None:
        first_tempo = DEFAULT_TEMPO_US

    base_bpm_exact = 60_000_000.0 / first_tempo
    base_bpm = max(30, min(300, int(round(base_bpm_exact))))

    # Conta mensagens SysEx, que serao ignoradas na reproducao GM.
    sysex_count = sum(1 for event in events if event["kind"] == "sysex")

    return {
        "path": path,
        "raw_size": len(raw),
        "midi_format": midi_format,
        "track_count": track_count,
        "division": division,
        "chunks": [tag for tag, _ in chunks],
        "events": events,
        "records": records,
        "available_sections": [name for name in SECTION_ORDER if name in available],
        "casm_sections": sorted(casm_info["sections"]),
        "ctab_count": casm_info["ctab_count"],
        "cseg_count": casm_info["cseg_count"],
        "final_tick": final_tick,
        "base_bpm": base_bpm,
        "base_bpm_exact": base_bpm_exact,
        "tempo_us": first_tempo,
        "tempo_found": tempo_found,
        "sysex_count": sysex_count,
        "missing_casm": missing_casm,
        "missing_midi": missing_midi,
    }


# ============================================================
# PREPARACAO DA REPRODUCAO E CONVERSAO PARA GENERAL MIDI
# ============================================================

def get_tempo_before_section(events: list[dict], start_index: int) -> int:
    tempo = DEFAULT_TEMPO_US
    for event in events[:start_index]:
        if event["kind"] == "meta" and event["meta_type"] == 0x51 and len(event["payload"]) == 3:
            value = int.from_bytes(event["payload"], "big")
            if value > 0:
                tempo = value
    return tempo


def event_to_gm_message(event: dict) -> Optional[int]:
    """Converte uma mensagem MIDI de canal para um DWORD midiOutShortMsg."""
    if event.get("kind") != "channel":
        return None

    status = event["status"]
    message_type = status & 0xF0
    source_channel = status & 0x0F
    target_channel = STYLE_CHANNEL_MAP.get(source_channel, source_channel)
    data = list(event["data"])

    # Percussao GM nao usa Program Change: os dois Rhythm sao reunidos no canal 10.
    if message_type == 0xC0 and target_channel == 9:
        return None

    # Os bancos Yamaha nao precisam ser reproduzidos literalmente no sintetizador GM.
    # CC0/CC32 sao normalizados para banco 0, mantendo o Program Change original.
    if message_type == 0xB0 and source_channel in STYLE_CHANNEL_MAP and data[0] in (0, 32):
        data[1] = 0

    target_status = message_type | target_channel
    data1 = data[0] if len(data) >= 1 else 0
    data2 = data[1] if len(data) >= 2 else 0
    return target_status | (data1 << 8) | (data2 << 16)


def is_note_message(event: dict) -> bool:
    if event.get("kind") != "channel":
        return False
    message_type = event["status"] & 0xF0
    return message_type in (0x80, 0x90)


def event_to_yamaha_message(event: dict) -> Optional[int]:
    """Empacota a mensagem original sem converter canal, banco ou programa."""
    if event.get("kind") != "channel":
        return None
    status = int(event["status"])
    data = list(event["data"])
    data1 = data[0] if len(data) >= 1 else 0
    data2 = data[1] if len(data) >= 2 else 0
    return status | (data1 << 8) | (data2 << 16)


def build_playback_plan(
    analysis: dict,
    section_name: str,
    target_bpm: int,
    profile: str = "windows_gm",
    remap_voices: bool = True,
    reduction_percent: int = 0,
    voice_overrides: dict | None = None,
    channel_volumes: dict | None = None,
) -> dict:
    """Prepara uma secao para Windows GM ou para o gerador interno do PSR-E483.

    windows_gm: conserva o mapeamento GM existente.
    psr_e483: conserva os canais Yamaha e bancos reconhecidos. Quando ativado,
    remapeia somente Program Changes cujo par MSB/LSB nao esteja na lista E483.
    """
    profile = str(profile).strip().lower()
    if profile not in ("windows_gm", "psr_e483"):
        raise ValueError("Perfil de reproducao desconhecido.")

    original_events = analysis["events"]
    remapped_voices: list[dict] = []
    if profile == "psr_e483" and remap_voices:
        events, remapped_voices = map_style_events_for_e483(original_events)
    else:
        events = list(original_events)

    if profile == "psr_e483":
        events = apply_voice_overrides(events, voice_overrides)
        events = apply_channel_volume_adjustments(events, channel_volumes)

    if int(reduction_percent) > 0:
        events = apply_cc7_reduction(events, int(reduction_percent))

    # A injecao de CC0/CC32 pode deslocar os indices. Recalcula os marcadores.
    records, _versions = find_section_records(events)
    record_index = next(
        (i for i, record in enumerate(records) if record["name"] == section_name),
        None,
    )
    if record_index is None:
        raise ValueError(f"A secao {section_name} nao foi encontrada.")

    record = records[record_index]
    start_index = record["index"]
    start_tick = record["tick"]
    if record_index + 1 < len(records):
        end_index = records[record_index + 1]["index"]
        end_tick = records[record_index + 1]["tick"]
    else:
        end_index = len(events)
        end_tick = analysis["final_tick"]

    if end_tick <= start_tick:
        raise ValueError(f"A secao {section_name} tem duracao nula ou marcadores fora de ordem.")

    first_section_index = min(item["index"] for item in records)
    prefix_messages: list[int] = []

    if profile == "windows_gm":
        # Inicializacao usada pelo sintetizador General MIDI do Windows.
        gm_channels = sorted(set(STYLE_CHANNEL_MAP.values()))
        for channel in gm_channels:
            prefix_messages.append(0xB0 | channel | (0 << 8) | (0 << 16))
            prefix_messages.append(0xB0 | channel | (32 << 8) | (0 << 16))
        message_converter = event_to_gm_message
    else:
        # No PSR-E483 nao se altera o canal nem se envia inicializacao GM 0/0.
        message_converter = event_to_yamaha_message

    for event in events[:first_section_index]:
        if event["kind"] != "channel" or is_note_message(event):
            continue
        message = message_converter(event)
        if message is not None:
            prefix_messages.append(message)

    division = analysis["division"]
    current_tempo = get_tempo_before_section(events, start_index)
    previous_tick = start_tick
    elapsed = 0.0
    scheduled: list[tuple[float, int]] = []

    for event in events[start_index:end_index]:
        tick = event["tick"]
        if tick < previous_tick:
            raise ValueError(f"A ordem temporal da secao {section_name} e invalida.")
        elapsed += (tick - previous_tick) * current_tempo / (division * 1_000_000.0)
        previous_tick = tick

        if event["kind"] == "meta" and event["meta_type"] == 0x51 and len(event["payload"]) == 3:
            new_tempo = int.from_bytes(event["payload"], "big")
            if new_tempo > 0:
                current_tempo = new_tempo
        elif event["kind"] == "channel":
            message = message_converter(event)
            if message is not None:
                scheduled.append((elapsed, message))

    elapsed += (end_tick - previous_tick) * current_tempo / (division * 1_000_000.0)

    target_bpm = max(30, min(300, int(target_bpm)))
    original_bpm = float(analysis.get("base_bpm_exact", analysis["base_bpm"]))
    time_scale = original_bpm / target_bpm

    return {
        "section": section_name,
        "prefix": prefix_messages,
        "events": [(when * time_scale, message) for when, message in scheduled],
        "duration": max(0.05, elapsed * time_scale),
        "bpm": target_bpm,
        "profile": profile,
        "remapped_voices": remapped_voices,
        "volume_reduction_percent": int(reduction_percent),
    }


# ============================================================
# API MIDI NATIVA DO WINDOWS (WINMM.DLL)
# ============================================================

class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("vDriverVersion", ctypes.c_uint32),
        ("szPname", ctypes.c_wchar * 32),
        ("wTechnology", ctypes.c_uint16),
        ("wVoices", ctypes.c_uint16),
        ("wNotes", ctypes.c_uint16),
        ("wChannelMask", ctypes.c_uint16),
        ("dwSupport", ctypes.c_uint32),
    ]


class MIDIHDR(ctypes.Structure):
    """Estrutura MIDIHDR da WinMM, com campos DWORD_PTR alinhados a ponteiro."""
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint32),
        ("dwBytesRecorded", ctypes.c_uint32),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint32),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
        ("dwOffset", ctypes.c_uint32),
        ("dwReserved", ctypes.c_size_t * 8),
    ]


MHDR_DONE = 0x00000001
# Mantem buffers que um driver excepcionalmente nao concluiu mesmo apos Reset.
_ORPHANED_SYSEX_BUFFERS = []


def load_winmm():
    if os.name != "nt":
        raise OSError("A reproducao MIDI desta versao requer Windows.")
    winmm = ctypes.WinDLL("winmm", use_last_error=True)
    handle_type = ctypes.c_void_p
    size_type = ctypes.c_size_t

    winmm.midiOutGetNumDevs.argtypes = []
    winmm.midiOutGetNumDevs.restype = ctypes.c_uint

    winmm.midiOutGetDevCapsW.argtypes = [
        size_type,
        ctypes.POINTER(MIDIOUTCAPSW),
        ctypes.c_uint,
    ]
    winmm.midiOutGetDevCapsW.restype = ctypes.c_uint

    winmm.midiOutOpen.argtypes = [
        ctypes.POINTER(handle_type),
        ctypes.c_uint,
        size_type,
        size_type,
        ctypes.c_uint,
    ]
    winmm.midiOutOpen.restype = ctypes.c_uint

    winmm.midiOutShortMsg.argtypes = [handle_type, ctypes.c_uint32]
    winmm.midiOutShortMsg.restype = ctypes.c_uint

    # Mensagens System Exclusive exigem MIDIHDR e os tres comandos longos.
    winmm.midiOutPrepareHeader.argtypes = [
        handle_type, ctypes.POINTER(MIDIHDR), ctypes.c_uint
    ]
    winmm.midiOutPrepareHeader.restype = ctypes.c_uint
    winmm.midiOutLongMsg.argtypes = [
        handle_type, ctypes.POINTER(MIDIHDR), ctypes.c_uint
    ]
    winmm.midiOutLongMsg.restype = ctypes.c_uint
    winmm.midiOutUnprepareHeader.argtypes = [
        handle_type, ctypes.POINTER(MIDIHDR), ctypes.c_uint
    ]
    winmm.midiOutUnprepareHeader.restype = ctypes.c_uint

    winmm.midiOutReset.argtypes = [handle_type]
    winmm.midiOutReset.restype = ctypes.c_uint

    winmm.midiOutClose.argtypes = [handle_type]
    winmm.midiOutClose.restype = ctypes.c_uint

    winmm.midiOutGetErrorTextW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
    winmm.midiOutGetErrorTextW.restype = ctypes.c_uint
    return winmm


def midi_error_text(winmm, code: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    try:
        result = winmm.midiOutGetErrorTextW(code, buffer, len(buffer))
        if result == 0 and buffer.value:
            return buffer.value
    except Exception:
        pass
    return f"Codigo de erro MIDI {code}."


class WindowsMidiOutput:
    """Abre uma saida MIDI do Windows e envia mensagens curtas MIDI."""

    @staticmethod
    def enumerate_devices() -> list[tuple[int, str]]:
        winmm = load_winmm()
        devices: list[tuple[int, str]] = []
        count = int(winmm.midiOutGetNumDevs())
        for device_id in range(count):
            caps = MIDIOUTCAPSW()
            result = winmm.midiOutGetDevCapsW(
                ctypes.c_size_t(device_id), ctypes.byref(caps), ctypes.sizeof(caps)
            )
            if result == 0:
                name = caps.szPname.strip() or f"Dispositivo MIDI {device_id}"
                devices.append((device_id, name))
        return devices

    def __init__(self, device_id: int):
        self.winmm = load_winmm()
        self.handle = ctypes.c_void_p()
        self.lock = threading.Lock()
        self._pending_sysex = []
        result = self.winmm.midiOutOpen(
            ctypes.byref(self.handle), int(device_id), 0, 0, 0
        )
        if result != 0:
            raise OSError(midi_error_text(self.winmm, int(result)))
        self.device_id = int(device_id)
        self.closed = False

    def _send_locked(self, message: int) -> None:
        if self.closed or not self.handle:
            raise OSError("A saida MIDI esta fechada.")
        result = self.winmm.midiOutShortMsg(self.handle, ctypes.c_uint32(message))
        if result != 0:
            raise OSError(midi_error_text(self.winmm, int(result)))

    def send(self, message: int) -> None:
        with self.lock:
            self._send_locked(message)

    def send_sysex(self, payload: bytes, timeout: float = 6.0) -> None:
        """Envia uma mensagem SysEx completa pela API MIDI longa da WinMM.

        A WinMM exige MIDIHDR preparado e buffer imutavel ate o sinal MHDR_DONE.
        Esta funcao aguarda a conclusao antes de liberar o buffer.
        """
        data = bytes(payload)
        if not data or data[0] != 0xF0:
            raise ValueError("Mensagem SysEx precisa comecar com F0.")
        if data[-1] != 0xF7:
            data += b"\xF7"
        if len(data) > 65535:
            raise ValueError("Mensagem SysEx excede o limite de 65535 bytes da WinMM.")

        with self.lock:
            if self.closed or not self.handle:
                raise OSError("A saida MIDI esta fechada.")

            buffer = ctypes.create_string_buffer(data, len(data))
            header = MIDIHDR()
            header.lpData = ctypes.cast(buffer, ctypes.c_void_p).value
            header.dwBufferLength = len(data)
            header.dwBytesRecorded = len(data)
            header.dwFlags = 0

            header_ptr = ctypes.byref(header)
            header_size = ctypes.sizeof(MIDIHDR)
            prepared = False
            result = self.winmm.midiOutPrepareHeader(
                self.handle, header_ptr, header_size
            )
            if result != 0:
                raise OSError(midi_error_text(self.winmm, int(result)))
            prepared = True

            try:
                result = self.winmm.midiOutLongMsg(
                    self.handle, header_ptr, header_size
                )
                if result != 0:
                    raise OSError(midi_error_text(self.winmm, int(result)))

                deadline = time.monotonic() + max(0.5, float(timeout))
                while not (int(header.dwFlags) & MHDR_DONE):
                    if time.monotonic() >= deadline:
                        # Solicita cancelamento e aguarda o driver liberar o buffer.
                        self.winmm.midiOutReset(self.handle)
                        reset_deadline = time.monotonic() + 2.0
                        while not (int(header.dwFlags) & MHDR_DONE) and time.monotonic() < reset_deadline:
                            time.sleep(0.002)
                        if not (int(header.dwFlags) & MHDR_DONE):
                            # Mantem as referencias vivas; nao libera memoria que o
                            # driver ainda pode estar utilizando.
                            self._pending_sysex.append((buffer, header, header_ptr, header_size))
                            prepared = False
                            raise TimeoutError(
                                "O dispositivo MIDI nao concluiu a mensagem SysEx; a saida foi reiniciada."
                            )
                        raise TimeoutError(
                            "A mensagem SysEx excedeu o tempo de envio; a saida MIDI foi reiniciada."
                        )
                    time.sleep(0.001)
            finally:
                if prepared:
                    unprepare_result = self.winmm.midiOutUnprepareHeader(
                        self.handle, header_ptr, header_size
                    )
                    if unprepare_result != 0:
                        # Se ainda estiver ocupada, preserva as referencias para
                        # evitar liberar o buffer antes de o driver terminar.
                        self._pending_sysex.append((buffer, header, header_ptr, header_size))
                        raise OSError(midi_error_text(self.winmm, int(unprepare_result)))

    def all_notes_off(self) -> None:
        with self.lock:
            if self.closed or not self.handle:
                return
            # All Sound Off (120) e All Notes Off (123) em todos os canais.
            for channel in range(16):
                self._send_locked(0xB0 | channel | (120 << 8))
                self._send_locked(0xB0 | channel | (123 << 8))

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            if self.handle:
                self.winmm.midiOutReset(self.handle)
                for buffer, header, header_ptr, header_size in self._pending_sysex:
                    deadline = time.monotonic() + 1.0
                    while not (int(header.dwFlags) & MHDR_DONE) and time.monotonic() < deadline:
                        time.sleep(0.002)
                    if int(header.dwFlags) & MHDR_DONE:
                        try:
                            self.winmm.midiOutUnprepareHeader(
                                self.handle, header_ptr, header_size
                            )
                        except Exception:
                            _ORPHANED_SYSEX_BUFFERS.append((buffer, header, header_ptr, header_size))
                    else:
                        _ORPHANED_SYSEX_BUFFERS.append((buffer, header, header_ptr, header_size))
                self._pending_sysex.clear()
                self.winmm.midiOutClose(self.handle)
            self.closed = True
            self.handle = ctypes.c_void_p()


# ============================================================
# TEMA ESCURO
# ============================================================

DARK_COLORS = {
    "window": wx.Colour(18, 22, 29),       # Fundo principal
    "panel": wx.Colour(24, 29, 38),        # Paineis e areas agrupadas
    "surface": wx.Colour(31, 38, 49),      # Botoes e caixas
    "field": wx.Colour(13, 17, 23),        # Campos de texto e selecao
    "text": wx.Colour(238, 242, 247),      # Texto principal
    "muted": wx.Colour(190, 199, 211),     # Texto secundario
    "border": wx.Colour(75, 88, 106),     # Bordas
    "accent": wx.Colour(48, 105, 165),    # Destaque
}


def apply_dark_theme(window: wx.Window) -> None:
    """Aplica cores escuras aos controles wx existentes, sem trocar os widgets."""
    try:
        window.SetBackgroundColour(DARK_COLORS["panel"])
        window.SetForegroundColour(DARK_COLORS["text"])
    except (AttributeError, RuntimeError):
        pass

    try:
        if isinstance(window, wx.Frame):
            window.SetBackgroundColour(DARK_COLORS["window"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.StaticText):
            window.SetBackgroundColour(DARK_COLORS["panel"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.StaticBox):
            window.SetBackgroundColour(DARK_COLORS["panel"])
            window.SetForegroundColour(DARK_COLORS["muted"])
        elif isinstance(window, wx.TextCtrl):
            window.SetBackgroundColour(DARK_COLORS["field"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.SpinCtrl):
            window.SetBackgroundColour(DARK_COLORS["field"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.Choice):
            window.SetBackgroundColour(DARK_COLORS["field"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.Button):
            window.SetBackgroundColour(DARK_COLORS["surface"])
            window.SetForegroundColour(DARK_COLORS["text"])
        elif isinstance(window, wx.ScrolledWindow):
            window.SetBackgroundColour(DARK_COLORS["panel"])
            window.SetForegroundColour(DARK_COLORS["text"])
    except (AttributeError, RuntimeError):
        # Alguns controles nativos do Windows nao permitem alterar todas as cores.
        # O tema nativo do wx sera ativado quando a versao instalada oferecer suporte.
        pass

    # Aplica o tema tambem aos controles internos de SpinCtrl e demais filhos.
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


# ============================================================
# INTERFACE ACESSIVEL WX PYTHON
# ============================================================

class ReproducerFrame(wx.Frame):
    def __init__(
        self, analysis: Optional[dict] = None, on_home=None, on_converter=None,
        on_adjustments=None, track_adjustments=None, playback_preferences=None,
    ):
        super().__init__(
            None,
            title="Reprodutor de Ritmos Yamaha STY - Acessivel com NVDA",
            size=(940, 820),
        )
        self.SetMinSize((780, 660))

        self.analysis: Optional[dict] = analysis
        self.on_home_callback = on_home
        self.on_converter_callback = on_converter
        self.on_adjustments_callback = on_adjustments
        self.track_adjustments = track_adjustments if isinstance(track_adjustments, dict) else {
            "voice_overrides": {}, "channel_volumes": {}
        }
        self.playback_preferences = playback_preferences or {}
        self.midi_devices: list[tuple[int, str]] = []
        self.profile_user_selected = False
        self.midi_output: Optional[WindowsMidiOutput] = None
        self.current_device_id: Optional[int] = None
        self.player_thread: Optional[threading.Thread] = None
        self.stop_event: Optional[threading.Event] = None
        self.section_buttons: dict[str, wx.Button] = {}
        self.active_section_name: Optional[str] = None
        self.playback_token = 0
        self.closing = False

        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)

        # Navegacao superior: retorna a tela inicial sem recarregar o arquivo.
        navigation_top = wx.BoxSizer(wx.HORIZONTAL)
        self.home_button = wx.Button(panel, label="Voltar a tela inicial")
        self.home_button.SetName("Voltar a tela inicial com o mesmo arquivo carregado")
        self.home_button.SetToolTip(
            "Fecha o reprodutor e retorna a tela inicial, preservando o arquivo ja carregado."
        )
        self.home_button.Bind(wx.EVT_BUTTON, self.on_go_home)
        navigation_top.Add(self.home_button, 0, wx.RIGHT, 8)

        # Navegacao direta sempre visivel no topo, inclusive quando a janela
        # possui diagnosticos adicionais (como no reprodutor SFF2).
        self.converter_button = wx.Button(panel, label="Ir para conversao")
        self.converter_button.SetName("Abrir diretamente o conversor do arquivo STY carregado")
        self.converter_button.SetToolTip(
            "Abre o conversor com o mesmo arquivo e preserva os ajustes de timbres e volumes."
        )
        self.converter_button.Bind(wx.EVT_BUTTON, self.on_go_converter)
        navigation_top.Add(self.converter_button, 0, wx.RIGHT, 8)

        self.adjustments_button = wx.Button(panel, label="Ajustar timbres e volumes")
        self.adjustments_button.SetName("Abrir a tela Ajustar timbres e volumes por parte")
        self.adjustments_button.SetToolTip(
            "Abre os ajustes individuais. Depois voce pode voltar ao reprodutor ou seguir ao conversor."
        )
        self.adjustments_button.Bind(wx.EVT_BUTTON, self.on_go_adjustments)
        navigation_top.Add(self.adjustments_button, 0)
        outer.Add(navigation_top, 0, wx.EXPAND | wx.ALL, 10)

        title = wx.StaticText(panel, label="REPRODUTOR DE RITMOS YAMAHA STY")
        title_font = title.GetFont()
        title_font.SetPointSize(title_font.GetPointSize() + 2)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        outer.Add(title, 0, wx.ALL, 10)

        intro = wx.StaticText(
            panel,
            label=(
                "O arquivo STY foi carregado na tela inicial. Pressione o botao da secao que deseja ouvir. "
                "Variacoes Main repetem em loop; introducoes, viradas e finalizacoes tocam uma vez. "
                "Pressione novamente o mesmo botao para parar."
            ),
        )
        intro.Wrap(900)
        outer.Add(intro, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Perfil de timbres: Windows GM ou gerador interno do PSR-E483.
        profile_row = wx.BoxSizer(wx.HORIZONTAL)
        profile_label = wx.StaticText(panel, label="Perfil de reproducao:")
        profile_row.Add(profile_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.profile_choice = wx.Choice(
            panel, choices=["Windows GM", "Yamaha PSR-E483"]
        )
        self.profile_choice.SetName(
            "Perfil de timbres: Windows GM ou gerador interno Yamaha PSR-E483"
        )
        self.profile_choice.SetSelection(0)
        self.profile_choice.Bind(wx.EVT_CHOICE, self.on_profile_choice)
        profile_row.Add(self.profile_choice, 1, wx.EXPAND)
        outer.Add(profile_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        # Dispositivo de saida MIDI
        device_row = wx.BoxSizer(wx.HORIZONTAL)
        device_label = wx.StaticText(panel, label="Dispositivo de saida MIDI:")
        device_row.Add(device_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.device_choice = wx.Choice(panel, choices=[])
        self.device_choice.SetName("Dispositivo de saida MIDI")
        self.device_choice.Bind(wx.EVT_CHOICE, self.on_device_choice_changed)
        device_row.Add(self.device_choice, 1, wx.EXPAND)
        self.refresh_devices_button = wx.Button(panel, label="Atualizar dispositivos")
        self.refresh_devices_button.SetName("Atualizar lista de dispositivos MIDI")
        self.refresh_devices_button.Bind(wx.EVT_BUTTON, self.on_refresh_devices)
        device_row.Add(self.refresh_devices_button, 0, wx.LEFT, 8)
        outer.Add(device_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Andamento. O comportamento de repeticao e automatico por tipo de secao.
        options_row = wx.BoxSizer(wx.HORIZONTAL)
        bpm_label = wx.StaticText(panel, label="Andamento (BPM):")
        options_row.Add(bpm_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.bpm_spin = wx.SpinCtrl(panel, min=30, max=300, initial=120, size=(95, -1))
        self.bpm_spin.SetName("Andamento em batidas por minuto; valor inicial capturado do STY")
        options_row.Add(self.bpm_spin, 0, wx.ALIGN_CENTER_VERTICAL)
        outer.Add(options_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        # Reducao CC7 igual a configuracao padrao do conversor, para que a previa
        # tenha nivel mais proximo do arquivo STY convertido.
        volume_row = wx.BoxSizer(wx.HORIZONTAL)
        volume_label = wx.StaticText(panel, label="Reducao de volume CC7 (%):")
        volume_row.Add(volume_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.volume_spin = wx.SpinCtrl(
            panel, min=0, max=100, initial=50, size=(95, -1)
        )
        self.volume_spin.SetName(
            "Percentual de reducao do volume CC7 das partes de acompanhamento, de zero a cem; padrao cinquenta"
        )
        volume_row.Add(self.volume_spin, 0, wx.ALIGN_CENTER_VERTICAL)
        volume_hint = wx.StaticText(
            panel, label="Padrao: 50%. Use 0 para manter o volume original."
        )
        volume_row.Add(volume_hint, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 10)
        outer.Add(volume_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        self.remap_voice_check = wx.CheckBox(
            panel,
            label="Substituir somente timbres incompatíveis com o PSR-E483",
        )
        self.remap_voice_check.SetName(
            "Ativar correspondencia individual dos timbres incompatíveis com o PSR-E483; desmarcado preserva os bancos originais"
        )
        self.remap_voice_check.SetValue(True)
        outer.Add(self.remap_voice_check, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.playback_mode_note = wx.StaticText(
            panel,
            label=(
                "Reproducao automatica: variacoes Main em loop; introducoes, "
                "viradas, Break e finalizacoes tocam uma vez e param."
            ),
        )
        self.playback_mode_note.SetName(
            "Variacoes principais repetem continuamente. Introducoes, viradas, Break e finalizacoes tocam uma vez."
        )
        self.playback_mode_note.Wrap(900)
        outer.Add(self.playback_mode_note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Botoes individuais de cada secao Yamaha.
        sections_label = wx.StaticText(panel, label="SECOES DO RITMO - CLIQUE PARA TOCAR / CLIQUE NOVAMENTE PARA PARAR:")
        outer.Add(sections_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)

        self.sections_panel = wx.ScrolledWindow(panel, style=wx.VSCROLL)
        self.sections_panel.SetName("Botoes das introducoes, variacoes, viradas e finalizacoes")
        self.sections_panel.SetScrollRate(0, 18)
        self.sections_sizer = wx.BoxSizer(wx.VERTICAL)
        self.sections_panel.SetSizer(self.sections_sizer)
        outer.Add(self.sections_panel, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Controles auxiliares. Os botoes de secao continuam disponiveis durante a reproducao.
        controls_row = wx.BoxSizer(wx.HORIZONTAL)
        self.compare_button = wx.Button(panel, label="Ouvir todas as secoes")
        self.compare_button.SetName("Ouvir todas as secoes em sequencia")
        self.compare_button.Bind(wx.EVT_BUTTON, self.on_compare)
        self.stop_button = wx.Button(panel, label="Parar qualquer reproducao")
        self.stop_button.SetName("Parar qualquer reproducao")
        self.stop_button.Bind(wx.EVT_BUTTON, self.on_stop)
        self.stop_button.Disable()
        controls_row.Add(self.compare_button, 0, wx.RIGHT, 8)
        controls_row.Add(self.stop_button, 0)
        outer.Add(controls_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        self.status = wx.StaticText(panel, label="Arquivo recebido da tela inicial.")
        self.status.SetName("Estado do reprodutor")
        self.status.Wrap(900)
        outer.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        panel.SetSizer(outer)
        self.CreateStatusBar()
        self.SetStatusText("Pronto.")

        # Aplica a paleta escura a toda a janela, incluindo os controles iniciais.
        self.SetBackgroundColour(DARK_COLORS["window"])
        panel.SetBackgroundColour(DARK_COLORS["panel"])
        apply_dark_theme(self)
        try:
            self.GetStatusBar().SetBackgroundColour(DARK_COLORS["surface"])
            self.GetStatusBar().SetForegroundColour(DARK_COLORS["text"])
        except (AttributeError, RuntimeError):
            pass

        available = self.analysis.get("available_sections", []) if self.analysis else []
        self.build_section_buttons(available)
        # Os botoes de secao sao dinamicos e precisam receber o tema escuro tambem.
        apply_dark_theme(self)
        if self.analysis:
            self.bpm_spin.SetValue(self.analysis.get("base_bpm", 120))
            loaded_path = self.analysis.get("path")
            loaded_name = Path(loaded_path).name if loaded_path else "arquivo STY"
            self.status.SetLabel(
                f"Arquivo recebido da tela inicial: {loaded_name}. "
                f"{len(available)} secao(oes) disponivel(is) para reproducao."
            )
            self.SetStatusText("Arquivo STY recebido da tela inicial.")
        else:
            self.status.SetLabel("Nenhum arquivo STY foi recebido da tela inicial.")
            self.SetStatusText("Aguardando arquivo STY.")
        self.on_refresh_devices(None)
        self._restore_playback_preferences()
        self.update_play_controls()
        self.Centre()
        preferred = self.section_buttons.get("Main A")
        if preferred is None and self.section_buttons:
            preferred = next(iter(self.section_buttons.values()))
        if preferred is not None:
            preferred.SetFocus()
        else:
            self.home_button.SetFocus()
        self.Bind(wx.EVT_CLOSE, self.on_close)

    def build_section_buttons(self, available_sections: list[str]):
        """Cria botoes somente para as secoes encontradas no arquivo STY."""
        self.sections_sizer.Clear(delete_windows=True)
        self.section_buttons.clear()

        available = set(available_sections)
        if not available:
            empty = wx.StaticText(
                self.sections_panel,
                label="Nenhuma secao disponivel no arquivo recebido da tela inicial.",
            )
            self.sections_sizer.Add(empty, 0, wx.ALL, 10)
        else:
            for group_label, group_names in SECTION_GROUPS:
                names = [name for name in group_names if name in available]
                if not names:
                    continue

                group = wx.StaticBoxSizer(wx.HORIZONTAL, self.sections_panel, group_label)
                buttons_sizer = wx.WrapSizer(wx.HORIZONTAL)

                for name in names:
                    label = SECTION_LABELS.get(name, name)
                    button = wx.Button(
                        self.sections_panel,
                        label=label,
                        size=(220, -1),
                    )
                    if name in MAIN_SECTIONS:
                        mode_description = "Esta variacao principal sera repetida continuamente em loop."
                    else:
                        mode_description = "Esta secao sera reproduzida uma vez e parara automaticamente."
                    button.SetName(
                        f"Reproduzir {label}. {mode_description} "
                        "Pressione novamente o mesmo botao para parar."
                    )
                    button.SetToolTip(
                        f"Reproduz {label}. {mode_description} "
                        "Pressione novamente este botao para interromper antes do fim, "
                        "ou outro botao para trocar de secao."
                    )
                    button.Bind(
                        wx.EVT_BUTTON,
                        lambda event, section=name: self.on_section_toggle(event, section),
                    )
                    self.section_buttons[name] = button
                    buttons_sizer.Add(button, 0, wx.ALL, 4)

                group.Add(buttons_sizer, 1, wx.EXPAND | wx.ALL, 5)
                self.sections_sizer.Add(group, 0, wx.EXPAND | wx.ALL, 4)

        self.sections_sizer.Layout()
        self.sections_panel.Layout()
        self.sections_panel.FitInside()
        apply_dark_theme(self.sections_panel)
        self.update_play_controls()

    def get_playback_profile(self) -> str:
        return "psr_e483" if self.profile_choice.GetSelection() == 1 else "windows_gm"

    def on_profile_choice(self, event):
        self.profile_user_selected = True
        profile_name = "Yamaha PSR-E483" if self.get_playback_profile() == "psr_e483" else "Windows GM"
        self.status.SetLabel(f"Perfil de timbres selecionado: {profile_name}.")
        self.SetStatusText(f"Perfil de reproducao: {profile_name}.")
        self.update_play_controls()
        event.Skip()

    def _auto_profile_from_selected_device(self):
        if self.profile_user_selected:
            return
        selection = self.device_choice.GetSelection()
        if selection == wx.NOT_FOUND or selection >= len(self.midi_devices):
            return
        device_name = self.midi_devices[selection][1].casefold()
        yamaha_device = any(
            token in device_name
            for token in ("psr-e483", "digital keyboard", "yamaha")
        )
        self.profile_choice.SetSelection(1 if yamaha_device else 0)

    def on_device_choice_changed(self, event):
        self._auto_profile_from_selected_device()
        self.update_play_controls()
        event.Skip()

    # --------------------------------------------------------
    # Dispositivos MIDI
    # --------------------------------------------------------
    def on_refresh_devices(self, event):
        current_id = self.current_device_id
        try:
            self.midi_devices = WindowsMidiOutput.enumerate_devices()
        except Exception as error:
            self.midi_devices = []
            self.device_choice.Clear()
            self.device_choice.Append("Saida MIDI indisponivel")
            self.device_choice.SetSelection(0)
            self.device_choice.Disable()
            self.status.SetLabel(f"Nao foi possivel consultar as saidas MIDI: {error}")
            self.SetStatusText("Falha ao consultar dispositivos MIDI.")
            return

        self.device_choice.Clear()
        if not self.midi_devices:
            self.device_choice.Append("Nenhuma saida MIDI encontrada no Windows")
            self.device_choice.SetSelection(0)
            self.device_choice.Disable()
            self.status.SetLabel(
                "Nenhuma saida MIDI foi encontrada. Verifique se existe um sintetizador MIDI instalado no Windows."
            )
            self.SetStatusText("Nenhum dispositivo MIDI encontrado.")
            return

        self.device_choice.Enable()
        for device_id, name in self.midi_devices:
            self.device_choice.Append(f"{device_id} - {name}")

        selected = 0
        for index, (device_id, _name) in enumerate(self.midi_devices):
            if device_id == current_id:
                selected = index
                break
        self.device_choice.SetSelection(selected)
        self._auto_profile_from_selected_device()
        self.status.SetLabel(f"Saidas MIDI encontradas: {len(self.midi_devices)}.")
        self.SetStatusText("Lista de saidas MIDI atualizada.")

    def ensure_midi_output(self):
        selection = self.device_choice.GetSelection()
        if selection == wx.NOT_FOUND or selection >= len(self.midi_devices):
            raise RuntimeError("Selecione uma saida MIDI disponivel no Windows.")
        device_id, _name = self.midi_devices[selection]

        if self.midi_output is not None and self.current_device_id == device_id:
            return

        if self.midi_output is not None:
            self.midi_output.close()
            self.midi_output = None
            self.current_device_id = None

        self.midi_output = WindowsMidiOutput(device_id)
        self.current_device_id = device_id

    # --------------------------------------------------------
    # Navegacao entre telas
    # --------------------------------------------------------
    def _navigate_to(self, callback, destination_name: str):
        """Encerra a reproducao com seguranca e troca de tela."""
        if self.worker_is_running():
            if not self.stop_playback(announce=False):
                wx.MessageBox(
                    "A reproducao ainda esta sendo encerrada. Tente novamente.",
                    "Aguarde a parada do MIDI",
                    wx.OK | wx.ICON_INFORMATION,
                    self,
                )
                return
        else:
            self._invalidate_finished_worker()

        if not callable(callback):
            wx.MessageBox(
                f"A acao para abrir {destination_name} nao foi configurada pela tela inicial.",
                "Navegacao indisponivel",
                wx.OK | wx.ICON_WARNING,
                self,
            )
            return

        try:
            callback()
        except Exception as error:
            wx.MessageBox(
                f"Nao foi possivel abrir {destination_name}.\n\nDetalhes: {error}",
                "Falha ao trocar de tela",
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return

        # O evento de fechamento libera a saida MIDI e finaliza a janela atual.
        self.Close()

    def on_go_home(self, event):
        self._navigate_to(self.on_home_callback, "a tela inicial")

    def on_go_converter(self, event):
        # Transfere BPM, perfil, dispositivo, reducao CC7 e opcao de timbres
        # para a tela de conversao. Antes, o callback era chamado sem argumentos
        # e o conversor voltava silenciosamente ao valor padrao de volume.
        callback = self.on_converter_callback
        if not callable(callback):
            self._navigate_to(callback, "o conversor")
            return
        preferences = self.get_playback_preferences()
        self._navigate_to(lambda: callback(preferences), "o conversor")

    def get_playback_preferences(self) -> dict:
        selection = self.device_choice.GetSelection()
        device_id = None
        device_name = None
        if 0 <= selection < len(self.midi_devices):
            device_id, device_name = self.midi_devices[selection]
        return {
            "device_id": device_id,
            "device_name": device_name,
            "profile": self.get_playback_profile(),
            "bpm": self.bpm_spin.GetValue(),
            "reduction_percent": self.volume_spin.GetValue(),
            "remap_voices": self.remap_voice_check.GetValue(),
        }

    def _restore_playback_preferences(self):
        prefs = self.playback_preferences or {}
        wanted_id = prefs.get("device_id")
        if wanted_id is not None:
            for index, (device_id, _name) in enumerate(self.midi_devices):
                if device_id == wanted_id:
                    self.device_choice.SetSelection(index)
                    self.current_device_id = device_id
                    break
        profile = str(prefs.get("profile", "")).lower()
        if profile in ("psr_e483", "windows_gm"):
            self.profile_choice.SetSelection(1 if profile == "psr_e483" else 0)
        if prefs.get("bpm") is not None:
            self.bpm_spin.SetValue(max(30, min(300, int(prefs["bpm"]))))
        if prefs.get("reduction_percent") is not None:
            self.volume_spin.SetValue(max(0, min(100, int(prefs["reduction_percent"]))))
        if prefs.get("remap_voices") is not None:
            self.remap_voice_check.SetValue(bool(prefs["remap_voices"]))

    def on_go_adjustments(self, event):
        callback = self.on_adjustments_callback
        prefs = self.get_playback_preferences()
        if not callable(callback):
            wx.MessageBox(
                "A tela Ajusta Timbres nao foi carregada pelo init.py.",
                "Ajustes indisponiveis", wx.OK | wx.ICON_WARNING, self
            )
            return
        self._navigate_to(lambda: callback(prefs), "a tela Ajusta Timbres")

    # --------------------------------------------------------
    # Controles de reproducao
    # --------------------------------------------------------
    def worker_is_running(self) -> bool:
        return self.player_thread is not None and self.player_thread.is_alive()

    def update_play_controls(self):
        loaded = self.analysis is not None and bool(self.section_buttons)
        busy = self.worker_is_running()

        # Os botoes de secao ficam habilitados durante a reproducao. Isso permite
        # parar pelo mesmo botao ou trocar diretamente para outra secao, sem Tab.
        for name, button in self.section_buttons.items():
            label = SECTION_LABELS.get(name, name)
            is_active = busy and self.active_section_name == name
            if name in MAIN_SECTIONS:
                mode_description = "Repeticao continua em loop."
            else:
                mode_description = "Toca uma vez e para automaticamente."

            if is_active:
                button.SetLabel(f"Parar: {label}")
                button.SetName(
                    f"Parar reproducao de {label}. {mode_description}"
                )
                button.SetToolTip(
                    f"A secao {label} esta tocando. {mode_description} "
                    "Pressione este botao novamente para parar."
                )
            else:
                button.SetLabel(label)
                button.SetName(
                    f"Reproduzir {label}. {mode_description} "
                    "Pressione novamente o mesmo botao para parar."
                )
                button.SetToolTip(
                    f"Reproduz {label}. {mode_description} "
                    "Pressione novamente este botao para interromper, "
                    "ou outro botao de secao para trocar de reproducao."
                )
            button.Enable(loaded)

        self.compare_button.Enable(loaded and not busy)
        self.bpm_spin.Enable(loaded and not busy)
        self.volume_spin.Enable(loaded and not busy)
        self.remap_voice_check.Enable(
            loaded and not busy and self.get_playback_profile() == "psr_e483"
        )
        self.stop_button.Enable(busy)
        self.home_button.Enable(not busy)
        self.converter_button.Enable(not busy)
        self.adjustments_button.Enable(not busy)
        self.refresh_devices_button.Enable(not busy)
        self.device_choice.Enable(bool(self.midi_devices) and not busy)
        self.profile_choice.Enable(not busy)

    def _invalidate_finished_worker(self):
        """Limpa um worker que terminou, mesmo se o evento wx ainda estiver na fila."""
        if self.player_thread is not None and not self.player_thread.is_alive():
            self.playback_token += 1
            self.player_thread = None
            self.stop_event = None
            self.active_section_name = None

    def stop_playback(self, announce: bool = True) -> bool:
        """Solicita parada e aguarda a thread liberar a saida MIDI."""
        thread = self.player_thread
        stop_event = self.stop_event
        if stop_event is not None:
            stop_event.set()

        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
            if thread.is_alive():
                self.status.SetLabel("A parada ainda esta sendo processada. Tente novamente em instantes.")
                self.SetStatusText("Aguardando a parada da reproducao.")
                return False

        # Invalida callback de finalizacao que possa ter sido agendado pelo worker.
        self.playback_token += 1
        self.player_thread = None
        self.stop_event = None
        self.active_section_name = None
        if announce:
            self.status.SetLabel("Reproducao interrompida. O foco permanece no controle utilizado.")
            self.SetStatusText("Reproducao interrompida.")
        self.update_play_controls()
        return True

    def start_playback(
        self,
        section_names: list[str],
        active_section_name: Optional[str] = None,
    ):
        if self.analysis is None:
            raise RuntimeError("Carregue um arquivo STY antes de reproduzir.")
        self._invalidate_finished_worker()
        if self.worker_is_running():
            raise RuntimeError("Ja existe uma reproducao em andamento.")

        self.ensure_midi_output()
        bpm = self.bpm_spin.GetValue()
        profile = self.get_playback_profile()
        plans = [
            build_playback_plan(
                self.analysis, name, bpm, profile=profile,
                remap_voices=self.remap_voice_check.GetValue(),
                reduction_percent=self.volume_spin.GetValue(),
                voice_overrides=self.track_adjustments.get("voice_overrides", {}),
                channel_volumes=self.track_adjustments.get("channel_volumes", {}),
            )
            for name in section_names
        ]
        if not plans:
            raise RuntimeError("Nao ha secoes disponiveis para reproduzir.")

        # Somente uma reproducao individual de Main A-D entra em loop.
        # Intros, Fill In, Break e Endings sempre executam uma unica vez.
        repeat_main = len(section_names) == 1 and section_names[0] in MAIN_SECTIONS

        self.playback_token += 1
        playback_token = self.playback_token
        self.stop_event = threading.Event()
        self.active_section_name = active_section_name
        self.player_thread = threading.Thread(
            target=self.playback_worker,
            args=(plans, repeat_main, self.stop_event, playback_token),
            daemon=True,
            name="YamahaSTYPlayback",
        )
        self.player_thread.start()

        section_label = SECTION_LABELS.get(section_names[0], section_names[0])
        if len(section_names) == 1:
            if repeat_main:
                message = (
                    f"Tocando: {section_label}, em loop continuo. "
                    "Pressione novamente o botao desta secao para parar."
                )
            else:
                message = (
                    f"Tocando: {section_label}, uma vez. "
                    "A reproducao sera encerrada automaticamente."
                )
        else:
            message = "Audicao comparativa: reproduzindo cada secao uma vez, em sequencia."
        profile_label = "PSR-E483" if profile == "psr_e483" else "Windows GM"
        reduction = self.volume_spin.GetValue()
        remap_label = (
            "Substituicao individual de timbres incompatíveis ativada."
            if profile == "psr_e483" and self.remap_voice_check.GetValue()
            else "Bancos originais preservados."
        )
        message = (
            f"{message} Perfil de timbres: {profile_label}. "
            f"Reducao CC7: {reduction}%. {remap_label}"
        )
        self.status.SetLabel(message)
        self.SetStatusText(f"Reproducao iniciada pelo perfil {profile_label}.")
        self.update_play_controls()

    def on_section_toggle(self, event, section_name: str):
        """Alterna a secao acionada: toca, para ou troca a secao atual."""
        if self.worker_is_running() and self.active_section_name == section_name:
            self.stop_playback(announce=True)
            return

        # Se outra secao ou a audicao comparativa estiver tocando, interrompe-a
        # antes de iniciar a nova, mantendo o foco no botao que recebeu o clique.
        if self.worker_is_running():
            if not self.stop_playback(announce=False):
                return
        else:
            self._invalidate_finished_worker()

        try:
            self.start_playback(
                [section_name],
                active_section_name=section_name,
            )
        except Exception as error:
            self.active_section_name = None
            self.update_play_controls()
            self.status.SetLabel(f"Nao foi possivel reproduzir {SECTION_LABELS.get(section_name, section_name)}: {error}")
            self.SetStatusText("Falha ao iniciar reproducao.")
            wx.MessageBox(
                str(error),
                "Nao foi possivel iniciar a reproducao",
                wx.OK | wx.ICON_WARNING,
                self,
            )

    def on_compare(self, event):
        if self.analysis is None:
            return
        try:
            names = list(self.analysis["available_sections"])
            self.start_playback(names, active_section_name=None)
        except Exception as error:
            wx.MessageBox(str(error), "Nao foi possivel iniciar a audicao comparativa", wx.OK | wx.ICON_WARNING, self)
            self.status.SetLabel(f"Audicao comparativa nao iniciada: {error}")

    def playback_worker(
        self,
        plans: list[dict],
        repeat_one: bool,
        stop_event: threading.Event,
        playback_token: int,
    ):
        error_text = None
        try:
            output = self.midi_output
            if output is None:
                raise RuntimeError("A saida MIDI foi fechada antes da reproducao.")

            for plan_index, plan in enumerate(plans):
                if stop_event.is_set():
                    break
                wx.CallAfter(
                    self.set_worker_status,
                    playback_token,
                    f"Tocando: {SECTION_LABELS.get(plan['section'], plan['section'])}.",
                )

                repeat_this = repeat_one and len(plans) == 1
                while not stop_event.is_set():
                    output.all_notes_off()
                    for message in plan["prefix"]:
                        if stop_event.is_set():
                            break
                        output.send(message)

                    start_time = time.monotonic()
                    for event_time, message in plan["events"]:
                        wait_time = start_time + event_time - time.monotonic()
                        if wait_time > 0 and stop_event.wait(wait_time):
                            break
                        if stop_event.is_set():
                            break
                        output.send(message)

                    if stop_event.is_set():
                        break

                    remaining = start_time + plan["duration"] - time.monotonic()
                    if remaining > 0 and stop_event.wait(remaining):
                        break

                    if not repeat_this:
                        break

                output.all_notes_off()
                if stop_event.is_set():
                    break
                if plan_index < len(plans) - 1:
                    if stop_event.wait(0.25):
                        break

        except Exception as error:
            error_text = str(error)
        finally:
            try:
                if self.midi_output is not None:
                    self.midi_output.all_notes_off()
            except Exception:
                pass
            if not self.closing:
                wx.CallAfter(self.playback_finished, error_text, playback_token)

    def set_worker_status(self, playback_token: int, message: str):
        if not self.closing and playback_token == self.playback_token:
            self.status.SetLabel(message)
            self.SetStatusText(message)

    def playback_finished(self, error_text: Optional[str], playback_token: int):
        if self.closing or playback_token != self.playback_token:
            return
        self.player_thread = None
        self.stop_event = None
        self.active_section_name = None
        if error_text:
            self.status.SetLabel(f"Erro durante a reproducao: {error_text}")
            self.SetStatusText("Erro durante a reproducao.")
            self.update_play_controls()
            wx.MessageBox(error_text, "Erro de reproducao MIDI", wx.OK | wx.ICON_ERROR, self)
        else:
            self.status.SetLabel("Reproducao finalizada. Os botoes das secoes continuam disponiveis.")
            self.SetStatusText("Reproducao finalizada.")
            self.update_play_controls()

    def on_stop(self, event):
        if self.worker_is_running():
            self.stop_playback(announce=True)
        else:
            self._invalidate_finished_worker()
            self.status.SetLabel("Nao ha reproducao em andamento.")
            self.SetStatusText("Reprodutor parado.")
            self.update_play_controls()

    def on_close(self, event):
        self.closing = True
        self.playback_token += 1
        if self.stop_event is not None:
            self.stop_event.set()
        if self.player_thread is not None and self.player_thread.is_alive():
            self.player_thread.join(timeout=1.5)
        if self.midi_output is not None:
            try:
                self.midi_output.close()
            except Exception:
                pass
            self.midi_output = None
        event.Skip()


if __name__ == "__main__":
    app = wx.App(False)
    wx.MessageBox(
        "O reprodutor integrado deve ser aberto pelo arquivo init.py.\n\n"
        "Carregue o arquivo STY na tela inicial para enviar a analise ao reprodutor.",
        "Yamaha STY",
        wx.OK | wx.ICON_INFORMATION,
    )
