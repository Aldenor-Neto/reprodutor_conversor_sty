# -*- coding: utf-8 -*-
"""
AJUSTADOR DE RITMOS YAMAHA PSR-E483 — VERSAO 5.1 COM CATALOGO EXPANSIVEL

Interface principal:
- Selecionar arquivo STY.
- Escolher a saida MIDI do PSR-E483.
- Para cada parte: trilha, reducao de volume (%) e botao Trocar [parte].
- A janela de timbres apresenta caixas de selecao acessiveis pelo NVDA.
- Ao marcar um timbre, a sequencia de teste comeca imediatamente e fica em loop.
- O botao OK interrompe a previa e confirma a escolha.
- Salva uma copia do STY, preservando o arquivo original.

A previa utiliza os motores ja existentes no projeto:
    reproduzir.py
    reprodutor_sff2.py
    yamaha_timbres.py

Esses tres arquivos devem permanecer na mesma pasta deste script.

Instalacao (Windows):
    py -m pip install wxPython

Integracao com o projeto principal:
    Substitua o arquivo ajusta_timbres.py na pasta do projeto e execute:
        py init.py

Modo independente (opcional):
    py ajusta_timbres.py

A previa reproduz os eventos MIDI do arquivo no teclado. Em estilos que
contenham blocos de audio/amostras, esses blocos nao sao reproduzidos pelo
motor MIDI; somente as partes MIDI podem ser ouvidas.
"""

from __future__ import annotations

from pathlib import Path
from collections import defaultdict
import threading
import time
import wx

try:
    import reproduzir
    import reprodutor_sff2
    from yamaha_timbres import (
        extract_style_track_inventory,
        resolve_e483_voice,
        get_e483_voice_options,
    )
except Exception as import_error:
    reproduzir = None
    reprodutor_sff2 = None
    extract_style_track_inventory = None
    MODULE_IMPORT_ERROR = import_error
else:
    MODULE_IMPORT_ERROR = None


# ============================================================
# NOMES DAS PARTES
# ============================================================

PART_DISPLAY = {
    "drum1": ("Rhy1", "Percussao 1"),
    "rhythm1": ("Rhy1", "Percussao 1"),
    "rhy1": ("Rhy1", "Percussao 1"),
    "drum2": ("Rhy2", "Percussao 2"),
    "rhythm2": ("Rhy2", "Percussao 2"),
    "rhy2": ("Rhy2", "Percussao 2"),
    "bass": ("Bass", "Baixo"),
    "chord1": ("Chd1", "Acordes 1"),
    "chd1": ("Chd1", "Acordes 1"),
    "chord2": ("Chd2", "Acordes 2"),
    "chd2": ("Chd2", "Acordes 2"),
    "pad": ("Pad", "Sustentacao harmonica"),
    "phrase1": ("Phr1", "Frases 1"),
    "phr1": ("Phr1", "Frases 1"),
    "phrase2": ("Phr2", "Frases 2"),
    "phr2": ("Phr2", "Frases 2"),
}


def compact_name(value: str) -> str:
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def sff2_source_part_names(analysis: dict) -> dict[int, str]:
    result: dict[int, str] = {}
    mappings = analysis.get("section_source_part_names", {})
    if isinstance(mappings, dict):
        for mapping in mappings.values():
            if isinstance(mapping, dict):
                for channel, part_name in mapping.items():
                    try:
                        result[int(channel)] = str(part_name)
                    except (TypeError, ValueError):
                        continue
    if not result:
        for record in analysis.get("channel_records", []):
            if record.get("tag") != "Ctb2":
                continue
            try:
                channel = int(record.get("source_channel_number"))
            except (TypeError, ValueError):
                continue
            result[channel] = str(
                record.get("part_name")
                or record.get("destination_part_name")
                or f"Canal {channel}"
            )
    return result


def display_part(part_name: str, channel: int) -> tuple[str, str]:
    name_key = compact_name(part_name)
    if name_key in PART_DISPLAY:
        return PART_DISPLAY[name_key]
    channel_defaults = {
        9: ("Rhy1", "Percussao 1"),
        10: ("Rhy2", "Percussao 2"),
        11: ("Bass", "Baixo"),
        12: ("Chd1", "Acordes 1"),
        13: ("Chd2", "Acordes 2"),
        14: ("Pad", "Sustentacao harmonica"),
        15: ("Phr1", "Frases 1"),
        16: ("Phr2", "Frases 2"),
    }
    if channel in channel_defaults:
        return channel_defaults[channel]
    return (f"Canal {channel}", str(part_name or "Parte MIDI"))


def voice_category(program: int, name: str = "") -> str:
    """Classifica um timbre pela familia General MIDI do Program Change."""
    program = max(0, min(127, int(program)))
    if 0 <= program <= 7:
        return "Pianos"
    if 8 <= program <= 15:
        return "Percussao afinada"
    if 16 <= program <= 20:
        return "Orgaos"
    if 21 <= program <= 23:
        return "Acordeoes e harmonicas"
    if 24 <= program <= 31:
        return "Guitarras"
    if 32 <= program <= 39:
        return "Baixos"
    if 40 <= program <= 51:
        return "Cordas"
    if 52 <= program <= 55:
        return "Corais e vozes"
    if 56 <= program <= 63:
        return "Metais"
    if 64 <= program <= 79:
        return "Sopros"
    if 80 <= program <= 87:
        return "Synth leads"
    if 88 <= program <= 95:
        return "Pads e sintetizadores"
    if 96 <= program <= 103:
        return "Efeitos sonoros"
    if 104 <= program <= 111:
        return "Instrumentos etnicos"
    if 112 <= program <= 119:
        return "Percussoes"
    return "Efeitos especiais"


def build_voice_options(item: dict) -> list[dict]:
    """Retorna o catalogo amplo do E483, sem restringir as partes melodicas.

    Rhy1/Rhy2 continuam recebendo somente kits de bateria. Para baixo,
    acordes, Pad e Phrase, todas as familias melodicas ficam disponiveis,
    inclusive guitarras, orgaos, metais, sopros, cordas e sintetizadores.
    """
    channel = int(item.get("channel", 0))
    part_name = str(item.get("part_name", ""))
    raw_options = get_e483_voice_options(part_name, channel)
    normalized_part_name = compact_name(part_name)
    is_drums = (
        str(item.get("part_role", "")).lower() == "drums"
        or normalized_part_name.startswith(("rhy", "drum"))
        or "rhythm" in normalized_part_name
        or "percuss" in normalized_part_name
    )
    options = []
    seen_patches = set()

    for raw in raw_options:
        msb = int(raw["msb"])
        lsb = int(raw["lsb"])
        program = int(raw["program"])
        patch = (msb, lsb, program)
        if patch in seen_patches:
            continue
        seen_patches.add(patch)
        name = str(raw.get("name") or f"Program Change {program + 1}")
        category = "Baterias" if is_drums else voice_category(program, name)
        options.append({
            "name": name,
            "category": category,
            "label": f"{category} — {name}",
            "msb": msb,
            "lsb": lsb,
            "program": program,
        })

    default_tuple = (
        int(item["default_msb"]),
        int(item["default_lsb"]),
        int(item["default_program"]),
    )
    if not any(
        (option["msb"], option["lsb"], option["program"]) == default_tuple
        for option in options
    ):
        name = str(item.get("default_name", "Timbre atual"))
        category = "Baterias" if is_drums else voice_category(default_tuple[2], name)
        options.append({
            "name": name,
            "category": category,
            "label": f"{category} — {name} (timbre atual do arquivo)",
            "msb": default_tuple[0],
            "lsb": default_tuple[1],
            "program": default_tuple[2],
        })

    category_order = [
        "Pianos", "Percussao afinada", "Orgaos", "Acordeoes e harmonicas",
        "Guitarras", "Baixos", "Cordas", "Corais e vozes", "Metais",
        "Sopros", "Synth leads", "Pads e sintetizadores", "Efeitos sonoros",
        "Instrumentos etnicos", "Percussoes", "Efeitos especiais", "Baterias",
    ]
    order = {name: index for index, name in enumerate(category_order)}
    options.sort(key=lambda option: (
        order.get(option["category"], len(order)),
        option["name"].casefold(),
        option["msb"], option["lsb"], option["program"],
    ))
    return options


# ============================================================
# LEITURA MIDI DO AJUSTADOR 4.0
# ============================================================

def read_vlq(data: bytes | bytearray, pos: int) -> tuple[int, int]:
    value = 0
    for _ in range(4):
        if pos >= len(data):
            raise ValueError("Evento MIDI incompleto.")
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, pos
    raise ValueError("Valor MIDI VLQ invalido.")


def scan_track(data: bytes | bytearray):
    offsets = {
        "cc7": defaultdict(list),
        "cc0": defaultdict(list),
        "cc32": defaultdict(list),
        "pc": defaultdict(list),
    }
    values = {
        "cc7": defaultdict(list),
        "cc0": defaultdict(list),
        "cc32": defaultdict(list),
        "pc": defaultdict(list),
    }

    pos = 0
    running_status = None
    while pos < len(data):
        _, pos = read_vlq(data, pos)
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
                length, payload_pos = read_vlq(data, pos)
                pos = payload_pos + length
                if pos > len(data):
                    raise ValueError("Mensagem SysEx incompleta.")
                running_status = None
                continue
            elif status == 0xFF:
                if pos >= len(data):
                    raise ValueError("Evento Meta incompleto.")
                pos += 1
                length, payload_pos = read_vlq(data, pos)
                pos = payload_pos + length
                if pos > len(data):
                    raise ValueError("Evento Meta incompleto.")
                running_status = None
                continue
            else:
                system_lengths = {
                    0xF1: 1, 0xF2: 2, 0xF3: 1, 0xF6: 0,
                    0xF8: 0, 0xF9: 0, 0xFA: 0, 0xFB: 0,
                    0xFC: 0, 0xFD: 0, 0xFE: 0,
                }
                if status not in system_lengths:
                    raise ValueError(f"Evento de sistema desconhecido: {status:02X}")
                pos += system_lengths[status]
                if pos > len(data):
                    raise ValueError("Evento de sistema incompleto.")
                if status < 0xF8:
                    running_status = None
                continue

        message_type = status & 0xF0
        channel = (status & 0x0F) + 1
        data_length = 1 if message_type in (0xC0, 0xD0) else 2
        end_pos = data_pos + data_length
        if end_pos > len(data):
            raise ValueError("Mensagem MIDI incompleta.")

        if message_type == 0xB0:
            controller = data[data_pos]
            value_pos = data_pos + 1
            value = data[value_pos]
            if controller == 7:
                offsets["cc7"][channel].append(value_pos)
                values["cc7"][channel].append(value)
            elif controller == 0:
                offsets["cc0"][channel].append(value_pos)
                values["cc0"][channel].append(value)
            elif controller == 32:
                offsets["cc32"][channel].append(value_pos)
                values["cc32"][channel].append(value)
        elif message_type == 0xC0:
            offsets["pc"][channel].append(data_pos)
            values["pc"][channel].append(data[data_pos])

        pos = end_pos
    return offsets, values


def read_sty(path: Path):
    raw = Path(path).read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        raise ValueError("O arquivo STY nao possui cabecalho MIDI MThd valido.")

    header_length = int.from_bytes(raw[4:8], "big")
    header_end = 8 + header_length
    if header_length < 6 or header_end > len(raw):
        raise ValueError("Cabecalho MIDI invalido.")

    track_count = int.from_bytes(raw[10:12], "big")
    chunks = []
    pos = header_end
    tracks_found = 0
    while pos < len(raw):
        if pos + 8 > len(raw):
            raise ValueError("Bloco incompleto no arquivo STY.")
        chunk_type = raw[pos:pos + 4]
        length = int.from_bytes(raw[pos + 4:pos + 8], "big")
        start = pos + 8
        end = start + length
        if end > len(raw):
            raise ValueError("Tamanho de bloco invalido no arquivo STY.")
        payload = raw[start:end]
        chunks.append((chunk_type, payload))
        if chunk_type == b"MTrk":
            tracks_found += 1
        pos = end

    if tracks_found != track_count or tracks_found == 0:
        raise ValueError("Quantidade de faixas MIDI invalida.")
    return raw[:header_end], chunks


def analyze_sty(path: Path):
    header, chunks = read_sty(path)
    values = {
        key: defaultdict(list)
        for key in ("cc7", "cc0", "cc32", "pc")
    }
    for chunk_type, payload in chunks:
        if chunk_type != b"MTrk":
            continue
        _, track_values = scan_track(payload)
        for key in values:
            for channel, items in track_values[key].items():
                values[key][channel].extend(items)
    return header, chunks, values


# ============================================================
# PROCESSAMENTO E SALVAMENTO DO STY
# ============================================================

def make_voice_prefix(channel: int, msb: int, lsb: int, pc: int) -> bytes:
    """Cria Bank Select MSB/LSB e Program Change no tick zero."""
    channel0 = int(channel) - 1
    if not 0 <= channel0 <= 15:
        raise ValueError(f"Canal MIDI invalido: {channel}")
    return bytes((
        0x00, 0xB0 | channel0, 0, int(msb) & 0x7F,
        0x00, 0xB0 | channel0, 32, int(lsb) & 0x7F,
        0x00, 0xC0 | channel0, int(pc) & 0x7F,
    ))


def process_sty(path: Path, reductions: dict, voice_changes: dict, overwrite=False):
    header, chunks, _ = analyze_sty(path)
    output_chunks = []
    changed_volume = 0
    changed_voice = 0
    total_cc7 = 0
    inserted_voice_events = 0
    first_track = True

    for chunk_type, payload in chunks:
        if chunk_type != b"MTrk":
            output_chunks.append((chunk_type, payload))
            continue

        offsets, _values = scan_track(payload)
        modified = bytearray(payload)

        # REDUCAO INDIVIDUAL DE VOLUME CC7.
        for channel, reduction in reductions.items():
            reduction = max(0, min(100, int(reduction)))
            positions = offsets["cc7"].get(int(channel), [])
            total_cc7 += len(positions)
            if reduction <= 0:
                continue
            factor = (100 - reduction) / 100.0
            for value_pos in positions:
                old_value = modified[value_pos]
                new_value = max(0, min(127, round(old_value * factor)))
                if old_value != new_value:
                    modified[value_pos] = new_value
                    changed_volume += 1

        # ALTERA TODOS OS EVENTOS EXISTENTES DESSES CANAIS.
        # Tambem injeta uma configuracao inicial no inicio da primeira faixa,
        # garantindo que o timbre escolhido seja aplicado antes das notas.
        for channel, voice in voice_changes.items():
            msb, lsb, pc = voice
            for key, new_value in (("cc0", msb), ("cc32", lsb), ("pc", pc)):
                for value_pos in offsets[key].get(int(channel), []):
                    old_value = modified[value_pos]
                    new_value = int(new_value) & 0x7F
                    if old_value != new_value:
                        modified[value_pos] = new_value
                        changed_voice += 1

        if first_track:
            prefix = bytearray()
            for channel, voice in sorted(voice_changes.items()):
                prefix.extend(make_voice_prefix(channel, *voice))
                inserted_voice_events += 3
            if prefix:
                modified = prefix + modified
            first_track = False

        output_chunks.append((chunk_type, bytes(modified)))

    source = Path(path)
    output_path = source.with_name(
        source.stem + " volume ajustado" + source.suffix
    )
    if output_path.exists() and not overwrite:
        raise FileExistsError(str(output_path))

    output = bytearray(header)
    for chunk_type, chunk_payload in output_chunks:
        output.extend(chunk_type)
        output.extend(len(chunk_payload).to_bytes(4, "big"))
        output.extend(chunk_payload)
    output_path.write_bytes(output)

    return output_path, changed_volume, changed_voice, total_cc7, inserted_voice_events


# ============================================================
# DIALOGO SOBREPOSTO PARA ESCOLHA DO TIMBRE
# ============================================================

class VoiceSelectionDialog(wx.Dialog):
    """Lista de caixas de selecao; cada escolha inicia a previa em loop."""

    def __init__(self, parent, display_name, options, selected_index, on_selection, on_confirm, on_hotkey_play_pause=None, on_hotkey_solo=None):
        style = wx.DEFAULT_DIALOG_STYLE & ~wx.CLOSE_BOX
        style |= wx.RESIZE_BORDER
        super().__init__(
            parent,
            title=f"Trocar timbre — {display_name}",
            size=(760, 680),
            style=style,
        )
        self.options = list(options)
        self.selected_index = max(0, min(int(selected_index), len(self.options) - 1)) if self.options else -1
        self.on_selection = on_selection
        self.on_confirm = on_confirm
        self.on_hotkey_play_pause = on_hotkey_play_pause
        self.on_hotkey_solo = on_hotkey_solo
        self.choice_checks = []

        panel = wx.Panel(self)
        layout = wx.BoxSizer(wx.VERTICAL)
        heading = wx.StaticText(
            panel,
            label=(
                f"Selecione o timbre para {display_name}. "
                "Expanda uma categoria para consultar os instrumentos. Ao marcar uma opcao, "
                "a sequencia de teste comeca a tocar e fica em loop. Pressione OK para confirmar."
            ),
        )
        heading.SetName(
            f"Selecao de timbre para {display_name}. "
            "As opcoes estao organizadas em categorias expansivas. "
            "Marque uma caixa para ouvir em loop. Pressione OK para parar e confirmar."
        )
        heading.Wrap(700)
        layout.Add(heading, 0, wx.EXPAND | wx.ALL, 10)

        self.options_panel = wx.ScrolledWindow(panel, style=wx.VSCROLL)
        self.options_panel.SetName(f"Lista de timbres para {display_name}")
        self.options_panel.SetScrollRate(0, 24)
        options_sizer = wx.BoxSizer(wx.VERTICAL)
        self.category_panes = {}
        grouped_options = {}
        for index, option in enumerate(self.options):
            grouped_options.setdefault(str(option.get("category", "Outros")), []).append(
                (index, option)
            )

        category_order = [
            "Pianos", "Percussao afinada", "Orgaos", "Acordeoes e harmonicas",
            "Guitarras", "Baixos", "Cordas", "Corais e vozes", "Metais",
            "Sopros", "Synth leads", "Pads e sintetizadores", "Efeitos sonoros",
            "Instrumentos etnicos", "Percussoes", "Efeitos especiais", "Baterias",
        ]
        categories = [name for name in category_order if name in grouped_options]
        categories.extend(sorted(set(grouped_options).difference(categories)))
        selected_category = (
            str(self.options[self.selected_index].get("category", ""))
            if 0 <= self.selected_index < len(self.options) else None
        )

        for category in categories:
            category_items = grouped_options[category]
            pane = wx.CollapsiblePane(
                self.options_panel,
                label=f"{category} ({len(category_items)} timbres)",
                style=wx.CP_DEFAULT_STYLE,
            )
            pane.SetName(
                f"Categoria {category}, com {len(category_items)} timbres. "
                "Use Enter ou Espaco para expandir ou recolher."
            )
            pane.Bind(wx.EVT_COLLAPSIBLEPANE_CHANGED, self._on_category_pane_changed)
            pane_window = pane.GetPane()
            pane_sizer = wx.BoxSizer(wx.VERTICAL)

            for index, option in category_items:
                checkbox_label = (
                    f"{option['name']} — MSB {option['msb']}, "
                    f"LSB {option['lsb']}, Program Change MIDI {option['program']}"
                )
                checkbox = wx.CheckBox(
                    pane_window,
                    id=wx.ID_ANY,
                    label=checkbox_label,
                    style=wx.CHK_2STATE,
                )
                checkbox.SetName(
                    f"{option['name']} da categoria {category} para {display_name}; "
                    f"MSB {option['msb']}; LSB {option['lsb']}; "
                    f"Program Change MIDI {option['program']}"
                )
                checkbox.SetValue(index == self.selected_index)
                checkbox.Bind(
                    wx.EVT_CHECKBOX,
                    lambda event, option_index=index: self._on_choice(event, option_index),
                )
                self.choice_checks.append(checkbox)
                pane_sizer.Add(checkbox, 0, wx.ALL | wx.ALIGN_LEFT, 5)

            pane_window.SetSizer(pane_sizer)
            pane.Collapse(category != selected_category)
            self.category_panes[category] = pane
            options_sizer.Add(pane, 0, wx.EXPAND | wx.ALL, 3)

        if not self.options:
            options_sizer.Add(
                wx.StaticText(self.options_panel, label="Nenhum timbre disponivel para esta parte."),
                0,
                wx.ALL,
                8,
            )

        self.options_panel.SetSizer(options_sizer)
        layout.Add(self.options_panel, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        button_row = wx.BoxSizer(wx.HORIZONTAL)
        button_row.AddStretchSpacer(1)
        self.ok_button = wx.Button(panel, id=wx.ID_OK, label="OK")
        self.ok_button.SetName(
            f"Parar a previa em loop e confirmar o timbre de {display_name}"
        )
        self.ok_button.SetDefault()
        self.ok_button.Bind(wx.EVT_BUTTON, self._on_ok)
        button_row.Add(self.ok_button, 0, wx.ALL, 10)
        layout.Add(button_row, 0, wx.EXPAND)

        panel.SetSizer(layout)
        self.SetMinSize((600, 460))
        self.CentreOnParent()
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self._hotkey_play_id = int(wx.NewIdRef())
        self._hotkey_solo_id = int(wx.NewIdRef())
        self.SetAcceleratorTable(wx.AcceleratorTable([
            (wx.ACCEL_NORMAL, wx.WXK_F5, self._hotkey_play_id),
            (wx.ACCEL_NORMAL, wx.WXK_F6, self._hotkey_solo_id),
        ]))
        self.Bind(wx.EVT_MENU, self._run_hotkey_play_pause, id=self._hotkey_play_id)
        self.Bind(wx.EVT_MENU, self._run_hotkey_solo, id=self._hotkey_solo_id)

        if self.choice_checks:
            focus_index = self.selected_index if self.selected_index >= 0 else 0
            wx.CallAfter(self.choice_checks[focus_index].SetFocus)
        else:
            wx.CallAfter(self.ok_button.SetFocus)

    def _on_category_pane_changed(self, event):
        pane = event.GetEventObject()
        try:
            self.options_panel.Layout()
            self.options_panel.FitInside()
        except (AttributeError, RuntimeError):
            pass
        event.Skip()

    def _run_hotkey_play_pause(self, event):
        if callable(self.on_hotkey_play_pause):
            self.on_hotkey_play_pause()

    def _run_hotkey_solo(self, event):
        if callable(self.on_hotkey_solo):
            self.on_hotkey_solo()

    def _on_choice(self, event, option_index):
        clicked = self.choice_checks[option_index]
        if not clicked.GetValue():
            clicked.SetValue(True)
            return

        for index, checkbox in enumerate(self.choice_checks):
            if index != option_index:
                checkbox.SetValue(False)

        self.selected_index = option_index
        if callable(self.on_selection):
            self.on_selection(option_index)
        event.Skip()

    def _on_ok(self, event):
        if callable(self.on_confirm):
            if not self.on_confirm():
                wx.MessageBox(
                    "A reproducao ainda esta sendo encerrada. Pressione OK novamente.",
                    "Aguardando parada do audio",
                    wx.OK | wx.ICON_INFORMATION,
                    self,
                )
                return
        if self.IsModal():
            self.EndModal(wx.ID_OK)

    def _on_key(self, event):
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            if callable(self.on_confirm) and not self.on_confirm():
                wx.MessageBox(
                    "A reproducao ainda esta sendo encerrada. Pressione Esc novamente.",
                    "Aguardando parada do audio", wx.OK | wx.ICON_INFORMATION, self
                )
                return
            if self.IsModal():
                self.EndModal(wx.ID_CANCEL)
            return
        event.Skip()

    def _on_close(self, event):
        if event.CanVeto():
            event.Veto()
        else:
            event.Skip()


# ============================================================
# JANELA PRINCIPAL
# ============================================================

class AdjusterFrame(wx.Frame):
    def __init__(
        self,
        analysis=None,
        style_format="SFF1",
        track_adjustments=None,
        playback_preferences=None,
        on_home=None,
        on_return=None,
        on_converter=None,
        return_label="reprodutor",
    ):
        super().__init__(
            None,
            title="Ajustador de ritmos Yamaha PSR-E483 — previa em loop",
            size=(1050, 800),
        )
        self.SetMinSize((850, 620))

        self.integration_mode = analysis is not None
        self.analysis: dict | None = analysis
        self.style_format = str(style_format or (analysis or {}).get("style_format", "SFF1")).upper()
        self.file_path: Path | None = None
        self.file_values = None
        self.inventory = []
        self.track_controls: dict[int, dict] = {}
        self.midi_devices: list[tuple[int, str]] = []
        self.midi_output = None
        self.playback_preferences = playback_preferences if isinstance(playback_preferences, dict) else {}
        try:
            self.global_reduction_percent = max(
                0, min(100, int(self.playback_preferences.get("reduction_percent", 0)))
            )
        except (TypeError, ValueError):
            self.global_reduction_percent = 0
        self.current_device_id = self.playback_preferences.get("device_id")
        self.preview_thread: threading.Thread | None = None
        self.preview_stop_event: threading.Event | None = None
        self.preview_pause_event: threading.Event | None = None
        self.preview_token = 0
        self.sequence_controls: list[dict] = []
        self.preview_solo_channel: int | None = None
        self.closing = False
        self.navigating = False
        self.on_home_callback = on_home
        self.on_return_callback = on_return
        self.on_converter_callback = on_converter
        self.return_label = str(return_label or "reprodutor")
        self.track_adjustments = track_adjustments if isinstance(track_adjustments, dict) else {}
        self.track_adjustments.setdefault("voice_overrides", {})
        self.track_adjustments.setdefault("channel_volumes", {})

        panel = wx.Panel(self)
        main = wx.BoxSizer(wx.VERTICAL)

        title = wx.StaticText(
            panel,
            label="Ajustador de volume e timbres — Yamaha PSR-E483",
        )
        font = title.GetFont()
        font.SetPointSize(font.GetPointSize() + 2)
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(font)
        main.Add(title, 0, wx.ALL, 10)

        self.global_volume_label = wx.StaticText(
            panel,
            label=(
                f"Reducao geral herdada da tela de reproducao: "
                f"{self.global_reduction_percent}%. Ela e aplicada a todas as trilhas; "
                "as reducoes individuais abaixo sao adicionais."
            ),
        )
        self.global_volume_label.SetName(
            "Reducao geral de volume herdada da tela de reproducao: "
            f"{self.global_reduction_percent} por cento. Aplicada a todas as trilhas, "
            "em conjunto com a reducao individual de cada trilha."
        )
        self.global_volume_label.Wrap(1000)
        main.Add(self.global_volume_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        file_row = wx.BoxSizer(wx.HORIZONTAL)
        self.file_text = wx.TextCtrl(
            panel,
            value="Nenhum arquivo selecionado",
            style=wx.TE_READONLY,
        )
        self.file_text.SetName("Caminho do arquivo STY selecionado")
        file_row.Add(self.file_text, 1, wx.RIGHT, 8)
        self.browse_button = wx.Button(panel, label="Selecionar arquivo STY...")
        self.browse_button.SetName("Selecionar arquivo STY para analisar e ajustar")
        self.browse_button.Bind(wx.EVT_BUTTON, self.on_browse)
        file_row.Add(self.browse_button, 0)
        if self.integration_mode:
            self.browse_button.Hide()
        main.Add(file_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        midi_row = wx.BoxSizer(wx.HORIZONTAL)
        midi_label = wx.StaticText(panel, label="Saida MIDI:")
        midi_row.Add(midi_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.device_choice = wx.Choice(panel, choices=[])
        self.device_choice.SetName("Dispositivo MIDI para reproduzir o STY no PSR-E483")
        midi_row.Add(self.device_choice, 1, wx.EXPAND | wx.RIGHT, 8)
        self.refresh_button = wx.Button(panel, label="Atualizar dispositivos")
        self.refresh_button.SetName("Atualizar a lista de saidas MIDI do Windows")
        self.refresh_button.Bind(wx.EVT_BUTTON, self.on_refresh_devices)
        midi_row.Add(self.refresh_button, 0)
        main.Add(midi_row, 0, wx.EXPAND | wx.ALL, 10)

        # Primeiro ficam as informacoes e instrucoes; as caixas de selecao
        # da sequencia aparecem logo abaixo, em ordem de leitura visual e
        # de navegacao pelo teclado.
        compatibility_label = wx.StaticText(panel, label="COMPATIBILIDADE DE TIMBRES COM O PSR-E483:")
        main.Add(compatibility_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.compatibility_details = wx.TextCtrl(
            panel, value="Carregue um Style para analisar os timbres.",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 100),
        )
        self.compatibility_details.SetName("Relacao de timbres incompatíveis detectados, trilha e timbre substituto previsto")
        main.Add(self.compatibility_details, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        instruction = wx.StaticText(
            panel,
            label=(
                "Marque as secoes desejadas e use Reproduzir sequencia selecionada para ouvir o ritmo. "
                "Em cada trilha, pressione Trocar e marque um timbre para iniciar a previa em loop. "
                "Ative Ouvir somente a trilha para escutar apenas a parte que esta sendo ajustada. "
                "Pressione OK na janela de timbres para parar e confirmar. Atalhos: F5 reproduz/pausa; "
                "F6 ativa/desativa Solo para a proxima troca; Esc fecha esta janela."
            ),
        )
        instruction.Wrap(1000)
        main.Add(instruction, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # TRECHOS DISPONIVEIS PARA A SEQUENCIA DE TESTE.
        sequence_box = wx.StaticBoxSizer(wx.VERTICAL, panel, "TRECHOS PARA REPRODUCAO")
        sequence_note = wx.StaticText(
            panel,
            label=(
                "Cada posicao abaixo e uma caixa de selecao independente. Use Tab/Shift+Tab "
                "para percorrer Introducao, Main A, Viradas, Main B, Main A novamente "
                "e Finalizacao; pressione Espaco para marcar ou desmarcar. "
                "Somente posicoes compativeis com secoes encontradas no arquivo ficam disponiveis."
            ),
        )
        sequence_note.SetName(
            "Instrucoes: sete caixas de selecao para escolher os trechos; use Tab e Shift mais Tab para navegar e Espaco para marcar ou desmarcar"
        )
        sequence_note.Wrap(1000)
        sequence_box.Add(sequence_note, 0, wx.ALL, 5)

        # Sao apenas sete posicoes fixas de sequencia. Um painel comum, com
        # navegacao por Tab, evita a camada de rolagem que impedia o NVDA de
        # alcancar/anunciar corretamente as caixas na versao 3.3.1.
        self.sequence_panel = wx.Panel(panel, style=wx.TAB_TRAVERSAL)
        self.sequence_panel.SetName(
            "Painel de selecao dos sete trechos da sequencia de reproducao"
        )
        self.sequence_sizer = wx.BoxSizer(wx.VERTICAL)
        self.sequence_panel.SetSizer(self.sequence_sizer)
        sequence_box.Add(
            self.sequence_panel,
            0,
            wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM,
            5,
        )
        main.Add(sequence_box, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        sequence_actions = wx.BoxSizer(wx.HORIZONTAL)
        self.play_sequence_button = wx.Button(
            panel,
            label="Reproduzir sequencia selecionada",
        )
        self.play_sequence_button.SetName(
            "Reproduzir uma vez, na ordem, todos os trechos marcados na sequencia"
        )
        self.play_sequence_button.Bind(wx.EVT_BUTTON, self.on_start_sequence)
        sequence_actions.Add(self.play_sequence_button, 0, wx.RIGHT, 8)

        self.stop_sequence_button = wx.Button(panel, label="Parar reproducao")
        self.stop_sequence_button.SetName("Interromper imediatamente a reproducao MIDI")
        self.stop_sequence_button.Bind(wx.EVT_BUTTON, self.on_stop_sequence)
        self.stop_sequence_button.Disable()
        sequence_actions.Add(self.stop_sequence_button, 0)
        main.Add(sequence_actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.solo_track_check = wx.CheckBox(
            panel,
            label="Ouvir somente a trilha que estou ajustando na troca de timbre",
        )
        self.solo_track_check.SetName(
            "Quando marcado, a previa da janela de timbres reproduz somente a trilha atual; "
            "as outras partes ficam silenciosas."
        )
        self.solo_track_check.SetValue(False)
        main.Add(self.solo_track_check, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.scroller = wx.ScrolledWindow(panel, style=wx.VSCROLL)
        self.scroller.SetName("Lista de trilhas, reducao de volume e troca de timbre")
        self.scroller.SetScrollRate(0, 22)
        self.tracks_sizer = wx.BoxSizer(wx.VERTICAL)
        self.empty_label = wx.StaticText(
            self.scroller,
            label="Selecione um arquivo STY para exibir as trilhas.",
        )
        self.tracks_sizer.Add(self.empty_label, 0, wx.ALL, 12)
        self.scroller.SetSizer(self.tracks_sizer)
        main.Add(self.scroller, 1, wx.EXPAND | wx.ALL, 8)

        self.status = wx.StaticText(
            panel,
            label="Selecione um arquivo STY e a saida MIDI do PSR-E483.",
        )
        self.status.SetName("Estado do carregamento, reproducao e processamento")
        self.status.Wrap(1000)
        main.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)

        bottom = wx.BoxSizer(wx.HORIZONTAL)
        self.save_button = None
        self.home_button = None
        self.return_button = None
        self.converter_button = None

        if self.integration_mode:
            self.home_button = wx.Button(panel, label="Voltar para HOME")
            self.home_button.SetName("Voltar para a tela inicial do aplicativo")
            self.home_button.Bind(wx.EVT_BUTTON, self.on_go_home)
            bottom.Add(self.home_button, 0, wx.RIGHT, 8)

            return_text = "Voltar ao conversor" if self.return_label == "conversor" else "Voltar ao reprodutor"
            self.return_button = wx.Button(panel, label=return_text)
            self.return_button.SetName(f"Retornar ao {self.return_label} mantendo os ajustes realizados")
            self.return_button.Bind(wx.EVT_BUTTON, self.on_go_return)
            bottom.Add(self.return_button, 0, wx.RIGHT, 8)

            bottom.AddStretchSpacer(1)
            self.converter_button = wx.Button(panel, label="Ir para o conversor")
            self.converter_button.SetName("Abrir o conversor mantendo os ajustes de timbres e volumes")
            self.converter_button.Bind(wx.EVT_BUTTON, self.on_go_converter)
            if not callable(self.on_converter_callback):
                self.converter_button.Disable()
            bottom.Add(self.converter_button, 0)
        else:
            bottom.AddStretchSpacer(1)
            self.save_button = wx.Button(
                panel,
                label="Aplicar alteracoes e salvar arquivo modificado",
            )
            self.save_button.SetName("Aplicar reducoes e timbres escolhidos e salvar uma copia do STY")
            self.save_button.Bind(wx.EVT_BUTTON, self.on_save)
            self.save_button.SetDefault()
            self.save_button.Disable()
            bottom.Add(self.save_button, 0, wx.ALL, 12)

        main.Add(bottom, 0, wx.EXPAND | wx.ALL, 4)

        panel.SetSizer(main)
        self.CreateStatusBar()
        self.SetStatusText("Pronto.")
        self._refresh_device_list(initial=True)
        self._build_sequence_choices()

        if self.integration_mode:
            self._load_analysis_data(analysis, style_format)
            self.file_text.SetValue(str(self.file_path or analysis.get("path", "Arquivo STY carregado")))
            self.status.SetLabel(
                f"Arquivo {self.style_format} carregado. {len(self.inventory)} trilha(s) disponiveis para ajuste."
            )
            self.browse_button.Disable()
        self.Maximize(True)
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_frame_key)
        self._hotkey_play_id = int(wx.NewIdRef())
        self._hotkey_solo_id = int(wx.NewIdRef())
        self.SetAcceleratorTable(wx.AcceleratorTable([
            (wx.ACCEL_NORMAL, wx.WXK_F5, self._hotkey_play_id),
            (wx.ACCEL_NORMAL, wx.WXK_F6, self._hotkey_solo_id),
        ]))
        self.Bind(wx.EVT_MENU, self._hotkey_play_pause, id=self._hotkey_play_id)
        self.Bind(wx.EVT_MENU, self._hotkey_solo, id=self._hotkey_solo_id)
        self._update_compatibility_details()
        self._update_controls()
        if not self.integration_mode:
            self.browse_button.SetFocus()
        elif self.track_controls:
            next(iter(self.track_controls.values()))["voice_button"].SetFocus()

    # --------------------------------------------------------
    # ANALISE E INVENTARIO
    # --------------------------------------------------------

    def _load_analysis_data(self, analysis: dict, style_format: str = "SFF1"):
        """Inicializa a tela usando a analise ja carregada pelo init.py.

        Nesse modo integrado, os ajustes permanecem no dicionario compartilhado
        com o reprodutor e o conversor. Nao se faz uma segunda leitura MIDI do
        arquivo nem se tenta aplicar o salvamento local do modo independente.
        """
        if MODULE_IMPORT_ERROR is not None:
            raise RuntimeError(
                "Nao foi possivel importar os motores MIDI do projeto. "
                "Verifique reproduzir.py, reprodutor_sff2.py e yamaha_timbres.py. "
                f"Detalhes: {MODULE_IMPORT_ERROR}"
            )
        self.analysis = analysis
        self.style_format = str(style_format or analysis.get("style_format", "SFF1")).upper()
        source_path = analysis.get("path")
        self.file_path = Path(source_path) if source_path else None
        self.file_values = None
        self.inventory = self._build_inventory(analysis)
        self._build_sequence_choices()
        if not self.inventory:
            raise ValueError("Nenhuma trilha de acompanhamento foi identificada neste STY.")
        self._build_track_controls()

    def restore_native_selection_appearance(self):
        """Ponto de compatibilidade com init.py; os controles sao nativos."""
        try:
            self.Refresh()
        except Exception:
            pass

    def _preferences_for_device(self):
        """Atualiza as preferencias compartilhadas com a saida MIDI selecionada."""
        if self.device_choice.GetSelection() != wx.NOT_FOUND and self.device_choice.GetSelection() < len(self.midi_devices):
            device_id, device_name = self.midi_devices[self.device_choice.GetSelection()]
            self.playback_preferences["device_id"] = device_id
            self.playback_preferences["device_name"] = device_name
        self.playback_preferences["profile"] = "psr_e483"
        return self.playback_preferences

    def _navigate(self, callback, label):
        if self.navigating:
            return
        if not callable(callback):
            wx.MessageBox(
                f"A navegacao para {label} nao esta disponivel.",
                "Navegacao indisponivel",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        if not self.stop_preview(announce=False):
            return
        self._preferences_for_device()
        self.navigating = True
        self.Hide()
        self.close_output()
        self.Destroy()
        wx.CallAfter(callback)

    def on_go_home(self, event):
        self._navigate(self.on_home_callback, "HOME")

    def on_go_return(self, event):
        self._navigate(self.on_return_callback, self.return_label)

    def on_go_converter(self, event):
        self._navigate(self.on_converter_callback, "conversor")

    def _update_compatibility_details(self):
        """Mostra origem, incompatibilidade e destino proposto por trilha."""
        if not hasattr(self, "compatibility_details"):
            return
        lines = []
        for channel, controls in sorted(self.track_controls.items()):
            item = controls.get("item", {})
            if not item.get("default_changed"):
                continue
            selected = controls["options"][controls["selected_index"]]
            line = (
                f"{controls['display_name']}: {item.get('source_name', 'Timbre de origem')} "
                f"(MSB {item.get('source_msb', 0)}, LSB {item.get('source_lsb', 0)}, PC {item.get('source_program', 0)}) "
                f"-> substituto automatico: {item.get('default_name', 'Timbre do E483')} "
                f"(MSB {item.get('default_msb', 0)}, LSB {item.get('default_lsb', 0)}, PC {item.get('default_program', 0)})"
            )
            if controls.get("manually_selected"):
                line += f"\n  Escolha manual atual: {selected['label']} (MSB {selected['msb']}, LSB {selected['lsb']}, PC {selected['program']})"
            lines.append(line)
        if not lines:
            self.compatibility_details.SetValue(
                "Nenhuma incompatibilidade de timbre foi identificada na lista analisada. "
                "Os timbres reconhecidos serao preservados."
            )
        else:
            self.compatibility_details.SetValue(
                f"{len(lines)} trilha(s) com timbre que precisa de substituicao:\n\n" + "\n\n".join(lines)
            )

    def _on_frame_key(self, event):
        # Escape permanece no hook para fechar a janela.
        # F5 e F6 sao tratados pela tabela de aceleradores do frame,
        # que funciona mesmo com foco em controles filhos.
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            self.Close()
            return
        event.Skip()

    def _hotkey_play_pause(self, event=None):
        """F5: inicia a previa em loop ou pausa/retoma a reproducao atual."""
        if not self.preview_is_running():
            self.start_preview(automatic=False, loop=True, solo_channel=None)
            return

        pause_event = self.preview_pause_event
        if pause_event is None:
            self.status.SetLabel(
                "A reproducao esta sendo iniciada ou encerrada. Aguarde um instante."
            )
            return

        if pause_event.is_set():
            pause_event.clear()
            self.status.SetLabel("Reproducao retomada do ponto em que foi pausada.")
            self.SetStatusText("Reproducao retomada.")
        else:
            pause_event.set()
            self.status.SetLabel("Reproducao pausada. Pressione F5 novamente para continuar.")
            self.SetStatusText("Reproducao pausada.")

    def _hotkey_solo(self, event=None):
        """F6: alterna o modo Solo para a proxima previa de troca de timbre."""
        value = not self.solo_track_check.GetValue()
        self.solo_track_check.SetValue(value)
        self.status.SetLabel(
            "Modo Solo ativado: a proxima previa de troca de timbre tocara somente a trilha escolhida."
            if value else
            "Modo Solo desativado: a previa tocara todas as partes."
        )
        self.SetStatusText("Modo Solo ativado." if value else "Modo Solo desativado.")

    def _toggle_solo_for_channel(self, channel: int):
        """F6 dentro da janela de timbres alterna Solo e atualiza a previa atual."""
        value = not self.solo_track_check.GetValue()
        self.solo_track_check.SetValue(value)
        display_name = self.track_controls.get(channel, {}).get("display_name", f"canal {channel}")
        if self.preview_is_running():
            self.status.SetLabel(
                f"Alterando previa: {'somente' if value else 'todas as partes, incluindo'} {display_name}."
            )
            self.start_preview(
                automatic=True,
                loop=True,
                solo_channel=channel if value else None,
            )
        else:
            self.status.SetLabel(
                f"Modo Solo {'ativado' if value else 'desativado'} para a proxima previa de {display_name}."
            )

    def _build_inventory(self, analysis: dict) -> list[dict]:
        part_map = sff2_source_part_names(analysis) if self.style_format == "SFF2" else None
        inventory = extract_style_track_inventory(
            analysis.get("events", []),
            style_format=self.style_format,
            part_names_by_channel=part_map,
        )
        if self.style_format == "SFF2" and part_map:
            inventory = [item for item in inventory if int(item["channel"]) in part_map]

        # Nao cria linhas para canais completamente ausentes do MIDI.
        used_channels = set()
        for event in analysis.get("events", []):
            if event.get("kind") == "channel":
                status = int(event.get("status", 0))
                if (status & 0xF0) in (0x80, 0x90, 0xB0, 0xC0):
                    used_channels.add((status & 0x0F) + 1)
        return [item for item in inventory if int(item["channel"]) in used_channels]

    def _load_style(self, path: Path):
        if MODULE_IMPORT_ERROR is not None:
            raise RuntimeError(
                "Nao foi possivel importar os motores de reproducao. Deixe "
                "reproduzir.py, reprodutor_sff2.py e yamaha_timbres.py na mesma "
                "pasta deste script.\n\nDetalhes: " + str(MODULE_IMPORT_ERROR)
            )

        self.style_format = reprodutor_sff2.detect_style_format(path)
        if self.style_format == "SFF2":
            analysis = reprodutor_sff2.read_sff2_file(path)
        else:
            analysis = reproduzir.read_sty_file(path)
            analysis["style_format"] = "SFF1"

        # A rotina local de leitura continua sendo usada para os controles CC7
        # e para a gravacao dos eventos MIDI no arquivo final.
        _header, _chunks, values = analyze_sty(path)
        inventory = self._build_inventory(analysis)
        if not inventory:
            raise ValueError("Nenhuma trilha de acompanhamento foi identificada neste STY.")
        self.analysis = analysis
        self._build_sequence_choices()
        self.file_values = values
        self.inventory = inventory
        self.file_path = Path(path)
        if not self.integration_mode:
            self.track_adjustments = {"voice_overrides": {}, "channel_volumes": {}}
        self.track_adjustments.setdefault("voice_overrides", {})
        self.track_adjustments.setdefault("channel_volumes", {})
        self._build_track_controls()
        self._update_compatibility_details()

    def _clear_track_controls(self, show_empty=False, message="Selecione um arquivo STY para exibir as trilhas."):
        """Remove os controles antigos e recria a mensagem vazia.

        Clear(delete_windows=True) destroi tambem os controles filhos. Por isso
        a mensagem precisa ser recriada, nunca reutilizada depois da limpeza.
        """
        self.tracks_sizer.Clear(delete_windows=True)
        self.track_controls.clear()
        self.empty_label = None
        if show_empty:
            self.empty_label = wx.StaticText(self.scroller, label=message)
            self.empty_label.SetName("Estado da lista de trilhas")
            self.tracks_sizer.Add(self.empty_label, 0, wx.ALL, 12)

    def _build_track_controls(self):
        self._clear_track_controls(show_empty=False)

        header_row = wx.BoxSizer(wx.HORIZONTAL)
        header_track = wx.StaticText(self.scroller, label="Trilha")
        header_track.SetName("Coluna Trilha")
        header_row.Add(header_track, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 10)
        header_volume = wx.StaticText(self.scroller, label="Reducao individual (%)")
        header_volume.SetName(
            "Coluna de reducao individual por trilha, adicional a reducao geral do reprodutor"
        )
        header_row.Add(header_volume, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 14)
        header_voice = wx.StaticText(self.scroller, label="Troca de timbre")
        header_voice.SetName("Coluna do botao para trocar o timbre")
        header_row.Add(header_voice, 0, wx.ALIGN_CENTER_VERTICAL)
        self.tracks_sizer.Add(header_row, 0, wx.EXPAND | wx.ALL, 6)

        for item in self.inventory:
            channel = int(item["channel"])
            short_name, friendly_name = display_part(item["part_name"], channel)
            display_name = f"{short_name} — {friendly_name} (canal {channel})"
            options = build_voice_options(item)
            if not options:
                continue

            default_tuple = (
                int(item["default_msb"]),
                int(item["default_lsb"]),
                int(item["default_program"]),
            )
            selected_index = next(
                (
                    index for index, option in enumerate(options)
                    if (option["msb"], option["lsb"], option["program"]) == default_tuple
                ),
                0,
            )
            manually_selected = False
            existing_overrides = self.track_adjustments.setdefault("voice_overrides", {})
            existing_override = existing_overrides.get(channel, existing_overrides.get(str(channel)))
            if isinstance(existing_override, dict):
                wanted = (
                    int(existing_override.get("msb", -1)),
                    int(existing_override.get("lsb", -1)),
                    int(existing_override.get("program", -1)),
                )
                match = next(
                    (idx for idx, option in enumerate(options)
                     if (option["msb"], option["lsb"], option["program"]) == wanted),
                    None,
                )
                if match is not None:
                    selected_index = match
                    manually_selected = True

            if self.file_values is not None:
                has_cc7 = bool(self.file_values["cc7"].get(channel))
            else:
                has_cc7 = bool(item.get("has_cc7", False))
            row = wx.BoxSizer(wx.HORIZONTAL)

            track_label = wx.StaticText(self.scroller, label=display_name)
            track_label.SetName(f"Trilha {display_name}")
            track_label.SetMinSize((220, -1))
            row.Add(track_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)

            current_voice_label = wx.StaticText(
                self.scroller,
                label=f"Timbre selecionado: {options[selected_index]['label']}",
            )
            current_voice_label.SetName(
                f"Timbre atualmente selecionado para {display_name}: {options[selected_index]['label']}"
            )
            current_voice_label.SetToolTip(
                f"Timbre atualmente selecionado: {options[selected_index]['label']}"
            )
            current_voice_label.SetMinSize((300, -1))
            current_voice_label.Wrap(360)
            row.Add(current_voice_label, 1, wx.EXPAND | wx.RIGHT, 8)

            initial_reduction = 50 if has_cc7 and not self.integration_mode else 0
            existing_volumes = self.track_adjustments.setdefault("channel_volumes", {})
            existing_volume = existing_volumes.get(channel, existing_volumes.get(str(channel)))
            if isinstance(existing_volume, dict) and has_cc7:
                base_value = max(1, int(existing_volume.get("base_cc7", item.get("base_cc7", 100))))
                target_value = max(0, min(127, int(existing_volume.get("target_cc7", base_value))))
                initial_reduction = max(0, min(100, round((1 - target_value / base_value) * 100)))
            volume_spin = wx.SpinCtrl(
                self.scroller,
                min=0,
                max=100,
                initial=initial_reduction if has_cc7 else 0,
                size=(85, -1),
            )
            volume_spin.SetName(
                f"Reducao individual de volume da trilha {display_name}, em porcentagem. "
                "Zero mantem o nivel original desta trilha antes da reducao geral; "
                "cem reduz esta trilha a zero."
            )
            volume_spin.SetToolTip(
                "Reducao individual dos eventos MIDI CC7 desta trilha, aplicada "
                "alem da reducao geral da tela de reproducao. Zero mantem o nivel "
                "original desta trilha antes da reducao geral."
            )
            if not has_cc7:
                volume_spin.Disable()
            row.Add(volume_spin, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 14)

            voice_button = wx.Button(self.scroller, label=f"Trocar {short_name}")
            voice_button.SetName(
                f"Trocar timbre da trilha {display_name}. "
                f"Timbre selecionado: {options[selected_index]['label']}. "
                "Abre uma lista de caixas de selecao e inicia a previa em loop ao escolher."
            )
            voice_button.SetToolTip(
                f"Timbre atual: {options[selected_index]['label']}. "
                "Pressione para testar outros timbres em loop."
            )
            # Nao combinar wx.EXPAND com wx.ALIGN_CENTER_VERTICAL: essa
            # combinacao causou a assercao C++ na versao anterior.
            row.Add(voice_button, 1, wx.EXPAND)

            self.tracks_sizer.Add(row, 0, wx.EXPAND | wx.ALL, 5)
            self.track_controls[channel] = {
                "item": item,
                "display_name": display_name,
                "short_name": short_name,
                "options": options,
                "default_index": selected_index,
                "selected_index": selected_index,
                "manually_selected": manually_selected,
                "volume_spin": volume_spin,
                "has_cc7": has_cc7,
                "voice_button": voice_button,
                "current_voice_label": current_voice_label,
            }

            voice_button.Bind(
                wx.EVT_BUTTON,
                lambda event, ch=channel: self.on_open_voice_dialog(event, ch),
            )
            volume_spin.Bind(
                wx.EVT_SPINCTRL,
                lambda event, ch=channel: self.on_volume_change(event, ch),
            )
            volume_spin.Bind(
                wx.EVT_KILL_FOCUS,
                lambda event, ch=channel: self.on_volume_change(event, ch),
            )

        self.scroller.Layout()
        self.scroller.FitInside()
        self.tracks_sizer.Layout()

    # --------------------------------------------------------
    # TRECHOS DISPONIVEIS E SEQUENCIA DE TESTE
    # --------------------------------------------------------

    def _pick_available(self, candidates: list[str]):
        """Retorna a primeira secao encontrada entre as alternativas informadas."""
        available = set((self.analysis or {}).get("available_sections", []))
        return next((name for name in candidates if name in available), None)

    def _build_sequence_choices(self):
        """Cria as sete caixas nativas da sequencia usada no ajustador antigo.

        Cada posicao representa uma etapa da sequencia de teste. As posicoes
        de Main A e Main A novamente apontam para a mesma secao, permitindo
        reproduzi-la duas vezes. Quando uma etapa nao existe no Style, sua
        caixa aparece identificada como indisponivel e fica desativada.
        """
        self.sequence_sizer.Clear(delete_windows=True)
        self.sequence_controls = []

        if not isinstance(self.analysis, dict):
            label = wx.StaticText(
                self.sequence_panel,
                label="Selecione um arquivo STY para listar os trechos disponiveis.",
            )
            label.SetName("Estado da lista de trechos: nenhum arquivo STY carregado")
            self.sequence_sizer.Add(label, 0, wx.ALL, 5)
            self.sequence_sizer.Layout()
            self.sequence_panel.Layout()
            self.Layout()
            return

        available = set(self.analysis.get("available_sections", []))

        # Mantem a mesma logica da versao antiga que o usuario identificou:
        # Intro B/A/C; duas variacoes principais; viradas A/B; Main A repetida;
        # e Ending B/A/C. As alternativas acomodam Styles com nomes diferentes.
        main_a = self._pick_available(["Main A", "Main B", "Main C", "Main D"])
        other_mains = [
            name for name in ("Main A", "Main B", "Main C", "Main D")
            if name in available and name != main_a
        ]
        main_b = other_mains[0] if other_mains else None
        intro = self._pick_available(["Intro B", "Intro A", "Intro C"])
        fill_a = self._pick_available(["Fill In AA", "Fill In CC"])
        fill_b = self._pick_available(["Fill In BB", "Fill In DD"])
        ending = self._pick_available(["Ending B", "Ending A", "Ending C"])

        choices = [
            ("intro", "Introducao", intro),
            ("main_a", "Main A", main_a),
            ("fill_a", "Virada A", fill_a),
            ("main_b", "Main B", main_b),
            ("fill_b", "Virada B", fill_b),
            ("main_a_again", "Main A novamente", main_a),
            ("ending", "Finalizacao", ending),
        ]

        for key, label, section_name in choices:
            if section_name:
                checkbox_label = label
                accessible_name = (
                    f"Incluir {label} na sequencia; secao real do arquivo: {section_name}"
                )
                help_text = (
                    f"Marcada: reproduz {section_name} nesta posicao da sequencia. "
                    "Desmarcada: ignora esta posicao. Pressione Espaco para alternar."
                )
            else:
                checkbox_label = f"{label} — indisponivel neste arquivo"
                accessible_name = (
                    f"{label} nao esta disponivel neste arquivo; caixa desativada"
                )
                help_text = "O Style carregado nao possui uma secao compativel com esta posicao."

            checkbox = wx.CheckBox(
                self.sequence_panel,
                label=checkbox_label,
                style=wx.CHK_2STATE,
            )
            checkbox.SetName(accessible_name)
            checkbox.SetHelpText(help_text)
            checkbox.SetToolTip(help_text)
            checkbox.SetValue(bool(section_name))
            checkbox.Enable(bool(section_name))
            checkbox.Bind(wx.EVT_CHECKBOX, self.on_sequence_selection_changed)
            self.sequence_sizer.Add(checkbox, 0, wx.ALL, 3)
            self.sequence_controls.append({
                "key": key,
                "label": label,
                "section": section_name,
                "control": checkbox,
            })

        if not any(item.get("section") for item in self.sequence_controls):
            label = wx.StaticText(
                self.sequence_panel,
                label="Nenhum trecho compativel foi identificado neste arquivo.",
            )
            label.SetName("Nenhuma secao disponivel para a sequencia de teste")
            self.sequence_sizer.Add(label, 0, wx.ALL, 5)

        self.sequence_sizer.Layout()
        # O painel recebe a altura natural das sete caixas: nao ha rolagem
        # interna nem controles escondidos fora da area de foco do NVDA.
        self.sequence_sizer.SetSizeHints(self.sequence_panel)
        self.sequence_panel.Layout()
        self.Layout()
        if hasattr(self, "play_sequence_button"):
            self._update_controls()

    def on_sequence_selection_changed(self, event):
        self._update_controls()
        event.Skip()

    def _selected_sequence(self) -> list[str]:
        sequence = [
            item["section"]
            for item in self.sequence_controls
            if item.get("section") and item["control"].GetValue()
        ]
        if not sequence:
            raise RuntimeError(
                "Nenhum trecho foi selecionado. Marque pelo menos uma introducao, variacao, virada ou finalizacao."
            )
        return sequence

    def on_start_sequence(self, event):
        """Toca uma vez a sequencia marcada, com todas as partes do ritmo."""
        self.start_preview(automatic=False, loop=False, solo_channel=None)

    def on_stop_sequence(self, event):
        self.stop_preview(announce=True)

    # --------------------------------------------------------
    # DISPOSITIVOS MIDI
    # --------------------------------------------------------

    def _refresh_device_list(self, initial=False):
        old_id = self.current_device_id
        try:
            devices = reproduzir.WindowsMidiOutput.enumerate_devices()
        except Exception as error:
            devices = []
            self.status.SetLabel(f"Nao foi possivel consultar as saidas MIDI: {error}")

        self.midi_devices = list(devices)
        self.device_choice.Clear()
        if not self.midi_devices:
            self.device_choice.Append("Nenhuma saida MIDI encontrada no Windows")
            self.device_choice.SetSelection(0)
            self.device_choice.Disable()
            return

        self.device_choice.Enable()
        for device_id, name in self.midi_devices:
            self.device_choice.Append(f"{device_id} — {name}")

        selected = None
        for index, (device_id, _name) in enumerate(self.midi_devices):
            if old_id is not None and device_id == old_id:
                selected = index
                break
        if selected is None:
            selected = next(
                (
                    index for index, (_device_id, name) in enumerate(self.midi_devices)
                    if any(key in name.casefold() for key in ("digital keyboard", "psr-e483", "keyboard"))
                ),
                0,
            )
        self.device_choice.SetSelection(selected)
        if initial:
            self.current_device_id = self.midi_devices[selected][0]

    def on_refresh_devices(self, event):
        self._refresh_device_list(initial=False)
        self.status.SetLabel(f"Saidas MIDI encontradas: {len(self.midi_devices)}.")

    def ensure_output(self):
        index = self.device_choice.GetSelection()
        if index == wx.NOT_FOUND or index >= len(self.midi_devices):
            raise RuntimeError(
                "Nenhuma saida MIDI esta selecionada. Escolha a saida do PSR-E483."
            )
        device_id, _name = self.midi_devices[index]
        if self.midi_output is not None and self.current_device_id == device_id:
            return
        self.close_output()
        self.midi_output = reproduzir.WindowsMidiOutput(device_id)
        self.current_device_id = device_id

    def close_output(self):
        output = self.midi_output
        self.midi_output = None
        if output is not None:
            try:
                output.close()
            except Exception:
                pass

    # --------------------------------------------------------
    # AJUSTES E PREVIA MIDI
    # --------------------------------------------------------

    def update_preview_volume_settings(self):
        channel_volumes = self.track_adjustments.setdefault("channel_volumes", {})
        for channel, controls in self.track_controls.items():
            if not controls["has_cc7"]:
                channel_volumes.pop(channel, None)
                channel_volumes.pop(str(channel), None)
                continue
            reduction = int(controls["volume_spin"].GetValue())
            base = max(0, min(127, int(controls["item"].get("base_cc7", 100))))
            if reduction <= 0:
                channel_volumes.pop(channel, None)
                channel_volumes.pop(str(channel), None)
            else:
                target = max(0, min(127, round(base * (100 - reduction) / 100.0)))
                channel_volumes[channel] = {
                    "base_cc7": base,
                    "target_cc7": target,
                }

    def on_volume_change(self, event, channel):
        self.update_preview_volume_settings()
        event.Skip()

    def _store_voice_choice(self, channel: int, option_index: int):
        controls = self.track_controls[channel]
        option_index = max(0, min(int(option_index), len(controls["options"]) - 1))
        controls["selected_index"] = option_index
        controls["manually_selected"] = True
        option = controls["options"][option_index]

        default_option = controls["options"][controls["default_index"]]
        overrides = self.track_adjustments.setdefault("voice_overrides", {})
        selected_tuple = (int(option["msb"]), int(option["lsb"]), int(option["program"]))
        default_tuple = (
            int(default_option["msb"]),
            int(default_option["lsb"]),
            int(default_option["program"]),
        )
        if selected_tuple == default_tuple:
            overrides.pop(channel, None)
            overrides.pop(str(channel), None)
        else:
            overrides[channel] = {
                "msb": selected_tuple[0],
                "lsb": selected_tuple[1],
                "program": selected_tuple[2],
                "name": option["label"],
            }

        button = controls["voice_button"]
        button.SetName(
            f"Trocar timbre da trilha {controls['display_name']}. "
            f"Timbre selecionado: {option['label']}. "
            "Abre uma lista de caixas de selecao e inicia a previa em loop ao escolher."
        )
        button.SetToolTip(f"Timbre selecionado: {option['label']}")

        voice_label = controls.get("current_voice_label")
        if voice_label is not None:
            voice_label.SetLabel(f"Timbre selecionado: {option['label']}")
            voice_label.SetName(
                f"Timbre atualmente selecionado para {controls['display_name']}: {option['label']}"
            )
            voice_label.SetToolTip(f"Timbre selecionado: {option['label']}")
            voice_label.Wrap(360)
        self.tracks_sizer.Layout()
        self.scroller.Layout()
        self.scroller.FitInside()
        self._update_compatibility_details()

    def on_voice_dialog_selection(self, channel: int, option_index: int):
        try:
            self._store_voice_choice(channel, option_index)
            self.update_preview_volume_settings()
            option = self.track_controls[channel]["options"][option_index]
            display_name = self.track_controls[channel]["display_name"]
            self.status.SetLabel(
                f"Testando {option['label']} na trilha {display_name}. "
                "A sequencia sera repetida em loop ate pressionar OK."
            )
            solo_channel = channel if self.solo_track_check.GetValue() else None
            self.start_preview(automatic=False, loop=True, solo_channel=solo_channel)
        except Exception as error:
            self.status.SetLabel(f"Nao foi possivel iniciar a previa: {error}")
            wx.MessageBox(
                str(error),
                "Falha na previa MIDI",
                wx.OK | wx.ICON_WARNING,
                self,
            )

    def on_open_voice_dialog(self, event, channel: int):
        if self.preview_is_running():
            self.status.SetLabel("A previa anterior ainda esta ativa. Pressione OK para encerra-la.")
            return

        controls = self.track_controls[channel]
        original_selected_index = controls["selected_index"]
        if self.solo_track_check.GetValue():
            self.status.SetLabel(
                f"Modo de trilha isolada ativado: somente {controls['display_name']} sera ouvido durante a escolha dos timbres."
            )
        else:
            self.status.SetLabel(
                "Modo completo: a sequencia sera reproduzida com todas as partes do acompanhamento."
            )
        dialog = VoiceSelectionDialog(
            self,
            controls["display_name"],
            controls["options"],
            controls["selected_index"],
            lambda option_index, ch=channel: self.on_voice_dialog_selection(ch, option_index),
            lambda: self.stop_preview(announce=False),
            on_hotkey_play_pause=self._hotkey_play_pause,
            on_hotkey_solo=lambda ch=channel: self._toggle_solo_for_channel(ch),
        )
        try:
            result = dialog.ShowModal()
            selected_index = dialog.selected_index
        finally:
            dialog.Destroy()

        if result == wx.ID_OK:
            # Enter/OK confirma a escolha atual e encerra o loop.
            if selected_index >= 0:
                self._store_voice_choice(channel, selected_index)
            selected = controls["options"][controls["selected_index"]]
            self.status.SetLabel(
                f"Timbre {selected['label']} confirmado para {controls['display_name']}."
            )
            self.SetStatusText("Timbre confirmado; reproducao interrompida.")
        elif result == wx.ID_CANCEL:
            # Esc fecha sem confirmar: restaura a escolha anterior.
            self._store_voice_choice(channel, original_selected_index)
            self.status.SetLabel("Selecao cancelada. O timbre anterior foi restaurado.")

    @staticmethod
    def _message_matches_channel(message: int, channel: int) -> bool:
        """Verifica o canal de uma mensagem MIDI curta empacotada pela WinMM."""
        status = int(message) & 0xFF
        if not 0x80 <= status <= 0xEF:
            return False
        return ((status & 0x0F) + 1) == int(channel)

    def _filter_plan_to_channel(self, plan: dict, channel: int) -> dict:
        """Mantem somente mensagens do canal pedido, preservando SysEx do SFF2."""
        filtered = dict(plan)
        if self.style_format == "SFF2":
            prefix = []
            for kind, payload in plan.get("prefix", []):
                if kind == "sysex":
                    # SysEx Yamaha pode conter configuracao global necessaria ao teclado.
                    prefix.append((kind, payload))
                elif kind == "short" and self._message_matches_channel(payload, channel):
                    prefix.append((kind, payload))
                elif kind not in ("short", "sysex"):
                    prefix.append((kind, payload))

            events = []
            for event_time, kind, payload in plan.get("events", []):
                if kind == "sysex" or (
                    kind == "short" and self._message_matches_channel(payload, channel)
                ):
                    events.append((event_time, kind, payload))
            filtered["prefix"] = prefix
            filtered["events"] = events
        else:
            filtered["prefix"] = [
                message for message in plan.get("prefix", [])
                if self._message_matches_channel(message, channel)
            ]
            filtered["events"] = [
                (event_time, message)
                for event_time, message in plan.get("events", [])
                if self._message_matches_channel(message, channel)
            ]

        filtered["solo_channel"] = int(channel)
        return filtered

    def _build_plans(self, solo_channel: int | None = None) -> list[dict]:
        sections = self._selected_sequence()
        bpm = max(30, min(300, int(self.analysis.get("base_bpm", 120))))
        voice_overrides = self.track_adjustments.get("voice_overrides", {})
        channel_volumes = self.track_adjustments.get("channel_volumes", {})
        reduction_percent = max(
            0,
            min(100, int(self.playback_preferences.get("reduction_percent", 0) or 0)),
        )

        if self.style_format == "SFF2":
            builder = reprodutor_sff2.build_sff2_playback_plan
            plans = [
                builder(
                    self.analysis,
                    section,
                    bpm,
                    profile="psr_e483",
                    remap_voices=True,
                    reduction_percent=reduction_percent,
                    voice_overrides=voice_overrides,
                    channel_volumes=channel_volumes,
                )
                for section in sections
            ]
        else:
            plans = [
                reproduzir.build_playback_plan(
                    self.analysis,
                    section,
                    bpm,
                    profile="psr_e483",
                    remap_voices=True,
                    reduction_percent=reduction_percent,
                    voice_overrides=voice_overrides,
                    channel_volumes=channel_volumes,
                )
                for section in sections
            ]

        if solo_channel is not None:
            plans = [self._filter_plan_to_channel(plan, solo_channel) for plan in plans]
        return plans

    def start_preview(self, automatic=False, loop=False, solo_channel: int | None = None):
        if self.closing:
            return
        if self.preview_is_running():
            if not self.stop_preview(announce=False):
                return
        try:
            self.update_preview_volume_settings()
            self.ensure_output()
            plans = self._build_plans(solo_channel=solo_channel)
            self.preview_solo_channel = solo_channel
            self.preview_token += 1
            token = self.preview_token
            stop_event = threading.Event()
            pause_event = threading.Event()
            self.preview_stop_event = stop_event
            self.preview_pause_event = pause_event
            self.preview_thread = threading.Thread(
                target=self._preview_worker,
                args=(plans, stop_event, pause_event, token, self.midi_output, bool(loop)),
                daemon=True,
                name="YamahaSTYVoicePreview",
            )
            self.preview_thread.start()
            if solo_channel is not None:
                part_name = self.track_controls.get(solo_channel, {}).get("display_name", f"canal {solo_channel}")
                message = f"Reproduzindo somente {part_name}. A sequencia marcada esta em loop."
            elif loop:
                message = f"Reproduzindo {len(plans)} trecho(s) em loop no PSR-E483."
            else:
                message = f"Reproduzindo uma vez a sequencia selecionada ({len(plans)} trecho(s))."
            self.status.SetLabel(message)
            self.SetStatusText("Previa MIDI iniciada.")
            self._update_controls()
        except Exception as error:
            self.preview_solo_channel = None
            self.status.SetLabel(f"Nao foi possivel iniciar a previa: {error}")
            if not automatic:
                wx.MessageBox(
                    str(error),
                    "Falha na previa MIDI",
                    wx.OK | wx.ICON_WARNING,
                    self,
                )

    def _send_action(self, output, action, is_sff2: bool):
        if is_sff2:
            kind, payload = action
            if kind == "sysex":
                output.send_sysex(payload)
            else:
                output.send(int(payload))
        else:
            output.send(int(action))

    def _preview_worker(self, plans, stop_event, pause_event, token, output, loop=False):
        error_text = None
        try:
            is_sff2 = self.style_format == "SFF2"
            while not stop_event.is_set():
                for plan in plans:
                    if stop_event.is_set():
                        break
                    output.all_notes_off()
                    for action in plan.get("prefix", []):
                        if stop_event.is_set():
                            break
                        while pause_event.is_set() and not stop_event.is_set():
                            stop_event.wait(0.05)
                        if not stop_event.is_set():
                            self._send_action(output, action, is_sff2)
                    if stop_event.is_set():
                        break

                    section_start = time.monotonic()
                    paused_total = 0.0
                    pause_silenced = False
                    for item in plan.get("events", []):
                        if is_sff2:
                            event_time, kind, payload = item
                            action = (kind, payload)
                        else:
                            event_time, payload = item
                            action = payload
                        target_time = section_start + float(event_time) + paused_total
                        while not stop_event.is_set():
                            if pause_event.is_set():
                                if not pause_silenced:
                                    output.all_notes_off()
                                    pause_silenced = True
                                pause_started = time.monotonic()
                                while pause_event.is_set() and not stop_event.is_set():
                                    stop_event.wait(0.05)
                                paused_duration = time.monotonic() - pause_started
                                paused_total += paused_duration
                                target_time += paused_duration
                                pause_silenced = False
                                continue
                            remaining = target_time - time.monotonic()
                            if remaining <= 0:
                                break
                            stop_event.wait(min(remaining, 0.05))
                        if stop_event.is_set():
                            break
                        self._send_action(output, action, is_sff2)

                    if stop_event.is_set():
                        break
                    end_time = section_start + float(plan.get("duration", 0.0)) + paused_total
                    while not stop_event.is_set():
                        if pause_event.is_set():
                            if not pause_silenced:
                                output.all_notes_off()
                                pause_silenced = True
                            pause_started = time.monotonic()
                            while pause_event.is_set() and not stop_event.is_set():
                                stop_event.wait(0.05)
                            paused_total += time.monotonic() - pause_started
                            end_time = section_start + float(plan.get("duration", 0.0)) + paused_total
                            pause_silenced = False
                            continue
                        remaining = end_time - time.monotonic()
                        if remaining <= 0:
                            break
                        stop_event.wait(min(remaining, 0.05))
                    output.all_notes_off()

                if not loop:
                    break
        except Exception as error:
            error_text = str(error)
        finally:
            try:
                output.all_notes_off()
            except Exception:
                pass
            if not self.closing:
                wx.CallAfter(self._preview_finished, error_text, token)

    def _preview_finished(self, error_text, token):
        if self.closing or token != self.preview_token:
            return
        self.preview_thread = None
        self.preview_stop_event = None
        self.preview_pause_event = None
        if error_text:
            self.status.SetLabel(f"Erro na previa MIDI: {error_text}")
            wx.MessageBox(
                error_text,
                "Erro de reproducao MIDI",
                wx.OK | wx.ICON_ERROR,
                self,
            )
        else:
            self.status.SetLabel("Sequencia de teste finalizada.")
        self.preview_solo_channel = None
        self._update_controls()

    def preview_is_running(self):
        return self.preview_thread is not None and self.preview_thread.is_alive()

    def stop_preview(self, announce=True):
        if self.preview_stop_event is not None:
            self.preview_stop_event.set()
        thread = self.preview_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=7.0)
            if thread.is_alive():
                self.status.SetLabel(
                    "A reproducao ainda esta sendo encerrada. Aguarde e pressione OK novamente."
                )
                return False

        self.preview_token += 1
        self.preview_thread = None
        self.preview_stop_event = None
        self.preview_pause_event = None
        self.preview_solo_channel = None
        if announce:
            self.status.SetLabel("Previa interrompida. As escolhas foram preservadas.")
        self._update_controls()
        return True

    def _update_controls(self):
        running = self.preview_is_running()
        self.device_choice.Enable(not running and bool(self.midi_devices))
        self.refresh_button.Enable(not running)
        self.play_sequence_button.Enable(
            not running and isinstance(self.analysis, dict) and bool(self.midi_devices)
            and any(item.get("section") and item["control"].GetValue() for item in self.sequence_controls)
        )
        self.stop_sequence_button.Enable(running)
        self.solo_track_check.Enable(not running and bool(self.track_controls))
        for item in self.sequence_controls:
            if item.get("section"):
                item["control"].Enable(not running)
        if self.integration_mode:
            self.browse_button.Disable()
            if self.home_button is not None:
                self.home_button.Enable(not running)
            if self.return_button is not None:
                self.return_button.Enable(not running)
            if self.converter_button is not None:
                self.converter_button.Enable(not running and callable(self.on_converter_callback))
        else:
            self.browse_button.Enable(not running)
            if self.save_button is not None:
                self.save_button.Enable(not running and self.file_path is not None)
        for controls in self.track_controls.values():
            controls["voice_button"].Enable(not running)
            controls["volume_spin"].Enable(not running and controls["has_cc7"])

    # --------------------------------------------------------
    # ABRIR ARQUIVO E SALVAR
    # --------------------------------------------------------

    def on_browse(self, event):
        dialog = wx.FileDialog(
            self,
            "Selecione um arquivo Yamaha Style",
            wildcard="Arquivos STY (*.sty)|*.sty|Todos os arquivos (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        )
        try:
            if dialog.ShowModal() != wx.ID_OK:
                return
            chosen = Path(dialog.GetPath())
        finally:
            dialog.Destroy()

        if self.preview_is_running() and not self.stop_preview(announce=False):
            return

        try:
            self._load_style(chosen)
            self.file_text.SetValue(str(chosen))
            warnings = list(self.analysis.get("warnings", []))
            if self.style_format == "SFF2" and self.analysis.get("audio_chunks"):
                warnings.append(
                    "O arquivo possui blocos de audio/amostras; a previa atual reproduz somente os eventos MIDI."
                )
            warning_text = " " + " ".join(warnings[:2]) if warnings else ""
            self.status.SetLabel(
                f"Arquivo {self.style_format} analisado. {len(self.inventory)} trilha(s) identificada(s)."
                + warning_text
            )
            self.SetStatusText(f"Arquivo {self.style_format} carregado.")
            self._update_controls()
        except Exception as error:
            self.file_path = None
            self.analysis = None
            self.file_values = None
            self.inventory = []
            self._build_sequence_choices()
            self._clear_track_controls(
                show_empty=True,
                message="Nao foi possivel carregar as trilhas. Selecione outro arquivo STY.",
            )
            self.scroller.Layout()
            self.scroller.FitInside()
            self.file_text.SetValue(str(chosen))
            self.status.SetLabel(f"Nao foi possivel carregar o arquivo: {error}")
            self.SetStatusText("Falha ao analisar o STY.")
            self.save_button.Disable()
            wx.MessageBox(
                "Nao foi possivel analisar o arquivo para reproducao e ajuste.\n\n"
                f"{error}",
                "Erro ao abrir STY",
                wx.OK | wx.ICON_ERROR,
                self,
            )

    def get_voice_changes(self) -> dict[int, tuple[int, int, int]]:
        changes = {}
        for channel, controls in self.track_controls.items():
            if not controls["manually_selected"]:
                continue
            option = controls["options"][controls["selected_index"]]
            changes[channel] = (
                int(option["msb"]),
                int(option["lsb"]),
                int(option["program"]),
            )
        return changes

    def on_save(self, event):
        if self.integration_mode:
            wx.MessageBox(
                "Neste modo, os ajustes sao compartilhados com o conversor. Retorne ao conversor para gerar o arquivo modificado.",
                "Salvamento pelo conversor",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        if self.file_path is None:
            wx.MessageBox(
                "Primeiro, selecione um arquivo STY.",
                "Arquivo nao selecionado",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            self.browse_button.SetFocus()
            return

        reductions = {
            channel: int(controls["volume_spin"].GetValue())
            if controls["has_cc7"] else 0
            for channel, controls in self.track_controls.items()
        }
        voice_changes = self.get_voice_changes()
        has_volume_adjustment = any(value > 0 for value in reductions.values())
        has_tone_adjustment = bool(voice_changes)
        if not has_volume_adjustment and not has_tone_adjustment:
            wx.MessageBox(
                "Nenhuma alteracao foi selecionada.\n\n"
                "Ajuste pelo menos um volume ou escolha um novo timbre.",
                "Sem alteracoes",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return

        output_path = self.file_path.with_name(
            self.file_path.stem + " volume ajustado" + self.file_path.suffix
        )
        overwrite = False
        if output_path.exists():
            answer = wx.MessageBox(
                f"Ja existe um arquivo com este nome:\n{output_path}\n\nDeseja substitui-lo?",
                "Confirmar substituicao",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                self,
            )
            if answer != wx.YES:
                return
            overwrite = True

        self.save_button.Disable()
        self.status.SetLabel("Processando o arquivo STY...")
        self.SetStatusText("Processando...")
        wx.YieldIfNeeded()
        try:
            (
                result_path,
                changed_volume,
                changed_voice,
                total_cc7,
                inserted_voice_events,
            ) = process_sty(
                self.file_path,
                reductions,
                voice_changes,
                overwrite,
            )
            message = (
                "Processamento concluido!\n\n"
                f"Eventos CC7 modificados: {changed_volume}\n"
                f"Eventos CC7 encontrados: {total_cc7}\n"
                f"Eventos de timbre existentes modificados: {changed_voice}\n"
                f"Eventos de timbre iniciais inseridos: {inserted_voice_events}\n\n"
                f"Arquivo salvo em:\n{result_path}\n\n"
                "O arquivo original foi preservado."
            )
            self.status.SetLabel("Concluido. Arquivo modificado salvo no mesmo diretorio.")
            self.SetStatusText("Processamento concluido.")
            wx.MessageBox(message, "Ritmo ajustado", wx.OK | wx.ICON_INFORMATION, self)
        except Exception as error:
            self.status.SetLabel("Nao foi possivel concluir o processamento.")
            self.SetStatusText("Erro no processamento.")
            wx.MessageBox(
                "O arquivo original nao foi alterado.\n\n"
                f"Detalhes:\n{error}",
                "Erro ao salvar",
                wx.OK | wx.ICON_ERROR,
                self,
            )
        finally:
            if self.save_button is not None:
                self.save_button.Enable(self.file_path is not None and not self.preview_is_running())

    # --------------------------------------------------------
    # ENCERRAMENTO
    # --------------------------------------------------------

    def on_close(self, event):
        self.closing = True
        if self.preview_stop_event is not None:
            self.preview_stop_event.set()
        thread = self.preview_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=7.0)
        self.close_output()
        if self.integration_mode and callable(self.on_return_callback) and not self.navigating:
            callback = self.on_return_callback
            self.navigating = True
            event.Skip()
            wx.CallAfter(callback)
            return
        event.Skip()


class AdjustTimbresFrame(AdjusterFrame):
    """Nome e assinatura esperados pelo init.py do projeto integrado."""

    def __init__(
        self,
        analysis: dict,
        style_format: str = "SFF1",
        track_adjustments=None,
        playback_preferences=None,
        on_home=None,
        on_return=None,
        on_converter=None,
        return_label="reprodutor",
    ):
        super().__init__(
            analysis=analysis,
            style_format=style_format,
            track_adjustments=track_adjustments,
            playback_preferences=playback_preferences,
            on_home=on_home,
            on_return=on_return,
            on_converter=on_converter,
            return_label=return_label,
        )


class AdjusterApp(wx.App):
    def OnInit(self):
        if MODULE_IMPORT_ERROR is not None:
            wx.MessageBox(
                "Nao foi possivel carregar os modulos do reprodutor.\n\n"
                "Confirme que reproduzir.py, reprodutor_sff2.py e yamaha_timbres.py "
                "estao na mesma pasta deste script.\n\n"
                f"Detalhes: {MODULE_IMPORT_ERROR}",
                "Dependencias ausentes",
                wx.OK | wx.ICON_ERROR,
            )
            return False
        frame = AdjusterFrame()
        frame.Show()
        return True


if __name__ == "__main__":
    app = AdjusterApp(False)
    app.MainLoop()
