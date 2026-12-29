from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import wx

try:
    import reproduzir
    import reprodutor_sff2
    import converte
    import ajusta_timbres
    import converter_sff2_sfg
except Exception as import_error:  # exibido depois que a aplicacao wx iniciar
    reproduzir = None
    reprodutor_sff2 = None
    converte = None
    ajusta_timbres = None
    converter_sff2_sfg = None
    MODULE_IMPORT_ERROR = import_error
else:
    MODULE_IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# PALETA ESCURA
# ---------------------------------------------------------------------------

DARK_COLORS = {
    "window": wx.Colour(18, 22, 29),
    "panel": wx.Colour(24, 29, 38),
    "surface": wx.Colour(31, 38, 49),
    "field": wx.Colour(13, 17, 23),
    "text": wx.Colour(238, 242, 247),
    "muted": wx.Colour(190, 199, 211),
    "border": wx.Colour(75, 88, 106),
    "accent": wx.Colour(48, 105, 165),
}


def apply_dark_theme(window: wx.Window) -> None:
    """Aplica o tema sem pintar por cima dos controles nativos de selecao."""
    native_selection = isinstance(window, (wx.CheckBox, wx.CollapsiblePane))

    if native_selection:
        # CheckBox e CollapsiblePane devem manter a pintura nativa do Windows.
        try:
            window.SetBackgroundColour(wx.NullColour)
            window.SetForegroundColour(wx.NullColour)
        except (AttributeError, RuntimeError):
            pass
    else:
        try:
            window.SetBackgroundColour(DARK_COLORS["panel"])
            window.SetForegroundColour(DARK_COLORS["text"])
        except (AttributeError, RuntimeError):
            pass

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
            elif isinstance(window, wx.StaticText):
                window.SetBackgroundColour(DARK_COLORS["panel"])
                window.SetForegroundColour(DARK_COLORS["text"])
            elif isinstance(window, wx.StaticBox):
                window.SetBackgroundColour(DARK_COLORS["panel"])
                window.SetForegroundColour(DARK_COLORS["muted"])
            elif isinstance(window, wx.Choice):
                window.SetBackgroundColour(DARK_COLORS["field"])
                window.SetForegroundColour(DARK_COLORS["text"])
            elif isinstance(window, wx.SpinCtrl):
                window.SetBackgroundColour(DARK_COLORS["field"])
                window.SetForegroundColour(DARK_COLORS["text"])
            elif isinstance(window, wx.ScrolledWindow):
                window.SetBackgroundColour(DARK_COLORS["panel"])
                window.SetForegroundColour(DARK_COLORS["text"])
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


def enable_windows_dark_mode(app: wx.App) -> None:
    """Solicita o modo escuro nativo nas versoes do wxPython que o oferecem."""
    if os.name != "nt":
        return
    method = getattr(app, "MSWEnableDarkMode", None)
    if callable(method):
        try:
            mode = getattr(wx.App, "DarkMode_Always", 1)
            method(mode)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# CONTROLE DA NAVEGACAO ENTRE JANELAS
# ---------------------------------------------------------------------------

class ApplicationController:
    """Mantem o arquivo carregado e controla qual janela esta aberta."""

    def __init__(self):
        self.current_path: Optional[Path] = None
        self.playback_analysis: Optional[dict] = None
        self.conversion_analysis: Optional[dict] = None
        self.active_frame: Optional[wx.Frame] = None
        self.style_format: Optional[str] = None
        self.track_adjustments = {"voice_overrides": {}, "channel_volumes": {}}
        self.playback_preferences = {}

    def activate_frame(self, frame: wx.Frame) -> None:
        self.active_frame = frame
        app = wx.GetApp()
        if app is not None:
            app.SetTopWindow(frame)
        frame.Maximize(True)
        frame.Show()
        frame.Raise()

    def show_home(self) -> None:
        """Recria a tela inicial com a analise em memoria, sem reler o STY."""
        frame = MainFrame(self)
        self.activate_frame(frame)

    def show_player(self, preferences=None) -> None:
        if preferences is not None:
            self.playback_preferences = dict(preferences)
        if self.current_path is None or self.playback_analysis is None:
            raise RuntimeError("Primeiro carregue um arquivo STY na tela inicial.")
        if reproduzir is None:
            raise RuntimeError("O modulo reproduzir.py nao foi encontrado.")

        style_format = self.playback_analysis.get("style_format", "SFF1")
        if style_format == "SFF2":
            if reprodutor_sff2 is None:
                raise RuntimeError("O modulo reprodutor_sff2.py nao foi encontrado.")
            frame = reprodutor_sff2.SFF2ReproducerFrame(
                analysis=self.playback_analysis,
                on_home=self.show_home,
                on_converter=self.show_converter,
                on_adjustments=lambda prefs: self.show_adjust_timbres(prefs, return_to="player"),
                track_adjustments=self.track_adjustments,
                playback_preferences=self.playback_preferences,
            )
        else:
            frame = reproduzir.ReproducerFrame(
                analysis=self.playback_analysis,
                on_home=self.show_home,
                on_converter=self.show_converter,
                on_adjustments=lambda prefs: self.show_adjust_timbres(prefs, return_to="player"),
                track_adjustments=self.track_adjustments,
                playback_preferences=self.playback_preferences,
            )
        self.activate_frame(frame)

    def show_adjust_timbres(self, preferences=None, return_to="player") -> None:
        if self.playback_analysis is None or self.current_path is None:
            raise RuntimeError("Primeiro carregue um arquivo STY na tela inicial.")
        if ajusta_timbres is None:
            raise RuntimeError("O modulo ajusta_timbres.py nao foi encontrado.")
        if preferences is not None:
            self.playback_preferences = dict(preferences)

        if return_to == "converter":
            back_callback = self.show_converter
        else:
            back_callback = lambda: self.show_player(self.playback_preferences)

        converter_callback = self.show_converter
        frame = ajusta_timbres.AdjustTimbresFrame(
            analysis=self.playback_analysis,
            style_format=self.style_format or "SFF1",
            track_adjustments=self.track_adjustments,
            playback_preferences=self.playback_preferences,
            on_home=self.show_home,
            on_return=back_callback,
            on_converter=converter_callback,
            return_label="conversor" if return_to == "converter" else "reprodutor",
        )
        apply_dark_theme(frame)
        restore_native = getattr(frame, "restore_native_selection_appearance", None)
        if callable(restore_native):
            restore_native()
            wx.CallAfter(restore_native)
        self.activate_frame(frame)

    def show_converter(self, preferences=None) -> None:
        if preferences is not None:
            self.playback_preferences = dict(preferences)
        if self.current_path is None or self.playback_analysis is None:
            raise RuntimeError("Primeiro carregue um arquivo STY na tela inicial.")

        style_format = self.playback_analysis.get("style_format", "SFF1")
        if style_format == "SFF2":
            if converter_sff2_sfg is None:
                raise RuntimeError("O modulo converter_sff2_sfg.py nao foi encontrado.")
            frame = converter_sff2_sfg.SFF2ConverterFrame(
                source_path=self.current_path,
                analysis=self.playback_analysis,
                track_adjustments=self.track_adjustments,
                playback_preferences=self.playback_preferences,
                on_home=self.show_home,
                on_player=self.show_player,
                on_adjustments=lambda: self.show_adjust_timbres(
                    self.playback_preferences, return_to="converter"
                ),
            )
            restore_native = getattr(frame, "restore_native_selection_appearance", None)
            if callable(restore_native):
                restore_native()
                wx.CallAfter(restore_native)
            self.activate_frame(frame)
            return

        if converte is None:
            raise RuntimeError("O modulo converte.py nao foi encontrado.")
        analysis = self.conversion_analysis
        if analysis is None:
            analysis = converte.analyze_style_file(self.current_path)
            self.conversion_analysis = analysis

        frame = converte.ConverterFrame(
            source_path=self.current_path,
            analysis=analysis,
            on_home=self.show_home,
            on_player=self.show_player,
            track_adjustments=self.track_adjustments,
            playback_preferences=self.playback_preferences,
        )
        apply_dark_theme(frame)
        self.activate_frame(frame)


# ---------------------------------------------------------------------------
# TELA INICIAL
# ---------------------------------------------------------------------------

class MainFrame(wx.Frame):
    def __init__(self, controller: ApplicationController):
        super().__init__(
            parent=None,
            title="Yamaha STY - Reprodutor e Conversor",
            size=(900, 760),
        )
        self.SetMinSize((760, 620))

        self.controller = controller
        self.current_path: Optional[Path] = controller.current_path
        self.playback_analysis: Optional[dict] = controller.playback_analysis
        self.conversion_analysis: Optional[dict] = controller.conversion_analysis

        panel = wx.Panel(self)
        panel.SetName("Tela principal do Reprodutor e Conversor Yamaha STY")
        main = wx.BoxSizer(wx.VERTICAL)

        # Cabecalho
        title = wx.StaticText(panel, label="YAMAHA STY")
        title.SetName("Titulo: Yamaha STY")
        title_font = title.GetFont()
        title_font.SetPointSize(title_font.GetPointSize() + 5)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        main.Add(title, 0, wx.ALL, 12)

        subtitle = wx.StaticText(
            panel,
            label="Reprodutor de ritmos e conversor Yamaha STY para PSR-E483",
        )
        subtitle.SetName("Subtitulo: Reprodutor de ritmos e conversor Yamaha STY para PSR-E483")
        subtitle.Wrap(850)
        main.Add(subtitle, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        file_group = wx.StaticBoxSizer(wx.VERTICAL, panel, "ARQUIVO DE ESTILO")

        file_description = wx.StaticText(
            panel,
        )
        file_description.Wrap(840)
        file_group.Add(file_description, 0, wx.EXPAND | wx.ALL, 8)

        file_row = wx.BoxSizer(wx.HORIZONTAL)
        self.load_button = wx.Button(panel, label="Carregar arquivo STY...")
        self.load_button.SetName("Carregar ou substituir arquivo de estilo Yamaha STY")
        self.load_button.SetToolTip(
            "Abre o seletor de arquivos para carregar ou substituir o arquivo STY."
        )
        self.load_button.Bind(wx.EVT_BUTTON, self.on_load_style)
        file_row.Add(self.load_button, 0, wx.RIGHT, 8)

        self.file_field = wx.TextCtrl(
            panel,
            value="Nenhum arquivo STY carregado.",
            style=wx.TE_READONLY,
        )
        self.file_field.SetName("Arquivo STY atualmente carregado")
        file_row.Add(self.file_field, 1, wx.EXPAND)
        file_group.Add(file_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        main.Add(file_group, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Grupo: informacoes do arquivo
        info_group = wx.StaticBoxSizer(wx.VERTICAL, panel, "INFORMACOES DO STY")
        self.info_text = wx.TextCtrl(
            panel,
            value=(
                "Nenhum arquivo carregado.\n\n"
                "Utilize o botao Carregar arquivo STY para selecionar um ritmo Yamaha."
            ),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 300),
        )
        self.info_text.SetName("Informacoes da analise do arquivo STY")
        self.info_text.SetInsertionPoint(0)
        info_group.Add(self.info_text, 1, wx.EXPAND | wx.ALL, 8)
        main.Add(info_group, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Status da operacao
        self.status = wx.StaticText(
            panel,
        )
        self.status.SetName("Estado do aplicativo")
        self.status.Wrap(850)
        main.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        # Acoes finais
        actions_group = wx.StaticBoxSizer(wx.VERTICAL, panel, "")
        actions_description = wx.StaticText(
            panel,
        )
        actions_group.Add(actions_description, 0, wx.ALL, 8)

        actions_row = wx.BoxSizer(wx.HORIZONTAL)
        self.player_button = wx.Button(panel, label="Abrir reprodutor")
        self.player_button.SetName("Abrir reprodutor de ritmos Yamaha STY")
        self.player_button.SetToolTip(
            "Abre o reprodutor com o arquivo STY que ja foi carregado nesta tela."
        )
        self.player_button.Bind(wx.EVT_BUTTON, self.on_open_player)
        self.player_button.Disable()
        actions_row.Add(self.player_button, 0, wx.RIGHT, 8)

        self.converter_button = wx.Button(panel, label="Abrir conversor SFF1 para E483")
        self.converter_button.SetName("Abrir conversor Yamaha SFF1 para PSR-E483")
        self.converter_button.SetToolTip(
            "Abre o conversor com o arquivo STY que ja foi carregado nesta tela."
        )
        self.converter_button.Bind(wx.EVT_BUTTON, self.on_open_converter)
        self.converter_button.Disable()
        actions_row.Add(self.converter_button, 0)

        actions_group.Add(actions_row, 0, wx.ALL, 8)
        main.Add(actions_group, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        panel.SetSizer(main)
        self.CreateStatusBar()
        self.SetStatusText("Pronto.")

        self.SetBackgroundColour(DARK_COLORS["window"])
        panel.SetBackgroundColour(DARK_COLORS["panel"])
        apply_dark_theme(self)

        self.Centre()
        self.Maximize(True)
        self.Bind(wx.EVT_CLOSE, self.on_close)
        if self.current_path is not None and self.playback_analysis is not None:
            self.restore_loaded_style()
        else:
            self.load_button.SetFocus()

    # ------------------------------------------------------------------
    # Carregamento e resumo do arquivo
    # ------------------------------------------------------------------

    def restore_loaded_style(self) -> None:
        """Restaura na tela inicial a analise que permanece em memoria."""
        if self.current_path is None or self.playback_analysis is None:
            return
        self.file_field.SetValue(str(self.current_path))
        self.info_text.SetValue(
            self.format_style_information(self.playback_analysis, self.conversion_analysis or {})
        )
        self.info_text.SetInsertionPoint(0)
        self.player_button.Enable(True)
        is_sff2 = self.playback_analysis.get("style_format") == "SFF2"
        self.converter_button.Enable(True)
        if is_sff2:
            self.converter_button.SetLabel("Abrir conversor SFF2/SFG para E483")
            self.converter_button.SetName("Abrir conversor SFF2/SFF GE para PSR-E483")
            self.converter_button.SetToolTip("Abre o conversor experimental SFF2/SFF GE para PSR-E483.")
        else:
            self.converter_button.SetLabel("Abrir conversor SFF1 para E483")
            self.converter_button.SetName("Abrir conversor Yamaha SFF1 para PSR-E483")
            self.converter_button.SetToolTip("Abre o conversor do Style SFF1 carregado para o PSR-E483.")
        self.status.SetLabel(
            f"Arquivo carregado: {self.current_path.name}. " +
            ("Formato SFF2/SFF GE; conversao experimental disponivel. " if is_sff2 else "") +
            "A analise foi preservada; o arquivo nao precisou ser lido novamente."
        )
        self.SetStatusText("Arquivo STY restaurado da memoria.")
        self.player_button.SetFocus()

    def on_load_style(self, event):
        dialog = wx.FileDialog(
            self,
            message="Selecione um arquivo de estilo Yamaha STY",
            wildcard=(
                "Arquivos Yamaha Style (*.sty)|*.sty|"
                "Todos os arquivos (*.*)|*.*"
            ),
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        )
        try:
            if dialog.ShowModal() != wx.ID_OK:
                return
            selected_path = Path(dialog.GetPath())
        finally:
            dialog.Destroy()

        self.load_style(selected_path)

    def load_style(self, path: Path) -> None:
        """Analisa o arquivo e identifica SFF1 ou SFF2/SFF GE."""
        if (reproduzir is None or converte is None or reprodutor_sff2 is None
                or ajusta_timbres is None or converter_sff2_sfg is None):
            self.show_error(
                "Nao foi possivel importar os modulos do projeto.\n\n"
                "Confirme se reproduzir.py, reprodutor_sff2.py, converte.py, ajusta_timbres.py, "
                "converter_sff2_sfg.py e yamaha_timbres.py estao na mesma pasta de init.py.\n\n"
                f"Detalhes: {MODULE_IMPORT_ERROR}"
            )
            return

        try:
            style_format = reprodutor_sff2.detect_style_format(path)
            if style_format == "SFF2":
                playback_analysis = reprodutor_sff2.read_sff2_file(path)
                conversion_analysis = {
                    "path": path,
                    "convertible": not bool(playback_analysis.get("audio_chunks")),
                    "status": "SFF2 - CONVERSAO EXPERIMENTAL",
                    "reasons": [],
                    "warnings": list(playback_analysis.get("warnings", [])),
                }
            else:
                playback_analysis = reproduzir.read_sty_file(path)
                playback_analysis["style_format"] = "SFF1"
                playback_analysis["style_format_label"] = "SFF1"
                conversion_analysis = converte.analyze_style_file(path)
        except Exception as error:
            self.show_error(
                "O arquivo nao foi carregado.\n\n"
                f"Arquivo: {path.name}\n\n"
                f"Motivo: {error}"
            )
            return

        previous_path = self.controller.current_path
        if previous_path is None or Path(previous_path) != Path(path):
            # Ajustes manuais pertencem ao arquivo anterior; nao devem vazar
            # para outro STY que utilize os mesmos numeros de canal.
            self.controller.track_adjustments = {"voice_overrides": {}, "channel_volumes": {}}
        self.current_path = path
        self.playback_analysis = playback_analysis
        self.conversion_analysis = conversion_analysis
        self.controller.current_path = path
        self.controller.playback_analysis = playback_analysis
        self.controller.conversion_analysis = conversion_analysis
        self.controller.style_format = style_format

        self.file_field.SetValue(str(path))
        self.info_text.SetValue(self.format_style_information(playback_analysis, conversion_analysis))
        self.info_text.SetInsertionPoint(0)
        self.player_button.Enable(True)
        is_sff2 = style_format == "SFF2"
        self.converter_button.Enable(True)
        if is_sff2:
            self.converter_button.SetLabel("Abrir conversor SFF2/SFG para E483")
            self.converter_button.SetName("Abrir conversor SFF2/SFF GE para PSR-E483")
            self.converter_button.SetToolTip("Abre o conversor experimental SFF2/SFF GE para PSR-E483.")
        else:
            self.converter_button.SetLabel("Abrir conversor SFF1 para E483")
            self.converter_button.SetName("Abrir conversor Yamaha SFF1 para PSR-E483")

        status_message = (
            f"Arquivo carregado: {path.name}. Formato {playback_analysis.get('style_format_label', style_format)}. "
            f"{len(playback_analysis.get('available_sections', []))} secao(oes) identificada(s)."
        )
        if is_sff2:
            status_message += " O conversor SFF2/SFG experimental esta disponivel; a conversao pode perder recursos SFF GE."
        elif not conversion_analysis.get("convertible", False):
            status_message += " O conversor podera apresentar os motivos de incompatibilidade."
        self.status.SetLabel(status_message)
        self.SetStatusText("Arquivo STY carregado e analisado.")
        self.player_button.SetFocus()

    @staticmethod
    def format_style_information(playback: dict, conversion: dict) -> str:
        path = Path(playback["path"])
        size_bytes = playback.get("raw_size", path.stat().st_size)
        size_kb = size_bytes / 1024
        sections = playback.get("available_sections", [])

        lines = [
            "ARQUIVO CARREGADO COM SUCESSO",
            "",
            f"Nome: {path.name}",
            f"Tamanho: {size_kb:.1f} KB ({size_bytes:,} bytes)",
            "",
            "INFORMACOES MIDI",
            f"Formato do estilo: {playback.get('style_format_label', playback.get('style_format', 'SFF1'))}",
            f"Formato MIDI: {playback.get('midi_format', 'Desconhecido')} (0 = formato 0)",
            f"Faixas MIDI: {playback.get('track_count', 'Desconhecido')}",
            f"Resolucao: {playback.get('division', 'Desconhecida')} ticks por semínima",
            f"Andamento: {playback.get('base_bpm', 120)} BPM",
        ]

        if playback.get("tempo_found"):
            lines.append(
                "Origem do BPM: evento MIDI Set Tempo encontrado "
                f"({playback.get('tempo_us')} microssegundos por semínima)."
            )
        else:
            lines.append("Origem do BPM: evento Set Tempo ausente; utilizado 120 BPM.")

        lines.extend([
            "",
            "ESTRUTURA CASM",
            f"CSEG: {playback.get('cseg_count', 0)}",
            f"Tabelas Ctab: {playback.get('ctab_count', 0)}",
            f"Tabelas Ctb2: {playback.get('ctb2_count', 0)}",
            f"Mensagens SysEx: {playback.get('sysex_count', 0)}",
            "",
            f"SECOES DISPONIVEIS ({len(sections)}):",
        ])
        channel_records = playback.get("channel_records", [])
        if channel_records:
            destination_names = {
                9: "Sub Rhythm",
                10: "Rhythm",
                11: "Bass",
                12: "Chord 1",
                13: "Chord 2",
                14: "Pad",
                15: "Phrase 1",
                16: "Phrase 2",
            }
            lines.extend(["", "MAPEAMENTO DE PARTES DO CASM/CTB2:"])
            for item in channel_records:
                section_text = ", ".join(item.get("sections", [])) or "Secao nao identificada"
                destination = item.get("destination_channel_number")
                destination_name = destination_names.get(destination, "Canal de destino")
                lines.append(
                    f"{section_text}: {item.get('part_name', 'Parte')} - "
                    f"canal de origem {item.get('source_channel_number', '?')} para "
                    f"{destination_name}, canal {destination}."
                )
            if playback.get("guitar_rules"):
                lines.append(
                    f"Regras NTR Guitar identificadas: {len(playback['guitar_rules'])}. "
                    "A previa nao calcula a transposicao de guitarra em tempo real."
                )

        if sections:
            lines.extend(f"- {name}" for name in sections)
        else:
            lines.append("Nenhuma secao identificada.")

        lines.extend([
            "",
            "COMPATIBILIDADE COM O PSR-E483",
            f"Situacao: {conversion.get('status', 'Nao analisada')}",
        ])
        reasons = conversion.get("reasons", [])
        warnings = conversion.get("warnings", [])
        if reasons:
            lines.append("Motivos/observacoes:")
            lines.extend(f"- {reason}" for reason in reasons)
        if warnings:
            lines.append("Avisos:")
            lines.extend(f"- {warning}" for warning in warnings)

        lines.extend([
            "",
            "OBSERVACAO SOBRE O FORMATO",
            (
                "Arquivo SFF2/SFF GE: o reprodutor experimental usa os mapeamentos de canal Ctb2. "
                "A previa nao aplica transposicao NTR/NTT/RTR em tempo real. A conversao ainda nao esta disponivel."
                if playback.get("style_format") == "SFF2"
                else "Arquivo SFF1: utiliza o reprodutor e conversor SFF1 habituais."
            ),
        ])
        playback_warnings = playback.get("warnings", [])
        if playback_warnings:
            lines.extend(["", "AVISOS DA ANALISE DO REPRODUTOR:"])
            lines.extend("- " + item for item in playback_warnings)

        lines.extend([
            "",
            "O arquivo original nao foi modificado.",
            "",
            (
                "Escolha Abrir reprodutor. O conversor SFF2 sera implementado posteriormente."
                if playback.get("style_format") == "SFF2"
                else "Escolha Abrir reprodutor ou Abrir conversor SFF1 para E483."
            ),
        ])
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Abertura do reprodutor; a tela inicial sera fechada em seguida.
    # ------------------------------------------------------------------

    def on_open_player(self, event):
        if self.current_path is None or self.playback_analysis is None:
            self.show_error("Primeiro carregue um arquivo STY.")
            return
        try:
            self.controller.show_player()
            self.Close()
        except Exception as error:
            self.show_error(
                "Nao foi possivel abrir o reprodutor.\n\n"
                f"Detalhes: {error}"
            )

    # ------------------------------------------------------------------
    # Abertura do conversor; a tela inicial sera fechada em seguida.
    # ------------------------------------------------------------------

    def on_open_converter(self, event):
        if self.current_path is None:
            self.show_error("Primeiro carregue um arquivo STY.")
            return
        try:
            self.controller.show_converter()
            self.Close()
        except Exception as error:
            self.show_error(
                "Nao foi possivel abrir o conversor.\n\n"
                f"Detalhes: {error}"
            )

    def show_error(self, message: str) -> None:
        wx.MessageBox(
            message,
            "Yamaha STY - Aviso",
            wx.OK | wx.ICON_WARNING,
            self,
        )
        self.status.SetLabel(message.splitlines()[0] if message else "Ocorreu um erro.")
        self.SetStatusText("Operacao nao concluida.")

    def on_close(self, event):
        event.Skip()


# ---------------------------------------------------------------------------
# INICIALIZACAO
# ---------------------------------------------------------------------------

class YamahaStyApp(wx.App):
    def OnInit(self):
        enable_windows_dark_mode(self)

        if MODULE_IMPORT_ERROR is not None:
            wx.MessageBox(
                "Nao foi possivel importar os modulos do projeto.\n\n"
                "Confirme se os arquivos reproduzir.py, reprodutor_sff2.py, "
                "converte.py e yamaha_timbres.py estao na mesma pasta de init.py.\n\n"
                f"Detalhes: {MODULE_IMPORT_ERROR}",
                "Erro ao iniciar Yamaha STY",
                wx.OK | wx.ICON_ERROR,
            )
            return False

        required_reproducer = ("read_sty_file", "ReproducerFrame")
        required_sff2 = ("detect_style_format", "read_sff2_file", "SFF2ReproducerFrame")
        required_converter = ("analyze_style_file", "ConverterFrame")
        missing = []
        missing.extend(f"reproduzir.{name}" for name in required_reproducer if not hasattr(reproduzir, name))
        missing.extend(f"reprodutor_sff2.{name}" for name in required_sff2 if not hasattr(reprodutor_sff2, name))
        missing.extend(f"converte.{name}" for name in required_converter if not hasattr(converte, name))
        if missing:
            wx.MessageBox(
                "Os modulos foram encontrados, mas faltam componentes esperados:\n\n"
                + "\n".join(missing)
                + "\n\nConfira se os modulos reproduzir.py, reprodutor_sff2.py e converte.py correspondem as versoes atuais do projeto.",
                "Incompatibilidade entre modulos",
                wx.OK | wx.ICON_ERROR,
            )
            return False

        self.controller = ApplicationController()
        frame = MainFrame(self.controller)
        self.controller.activate_frame(frame)
        return True


if __name__ == "__main__":
    app = YamahaStyApp(False)
    app.MainLoop()
