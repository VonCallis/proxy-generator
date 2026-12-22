"""ARES Proxy - painel de bancada para o coletor/validador de proxies.

Dois modos no mesmo arquivo (para empacotar como .exe unico):
  - modo engine: `ares_proxy --engine <args do gerador_proxy>` executa o motor real
    (gerador_proxy.main) e imprime o progresso, que a interface le em tempo real.
  - modo GUI (padrao): abre a janela e dispara o motor como subprocesso, lendo a
    saida linha a linha, sem travar a interface.

A interface nao reimplementa validacao: ela e um painel sobre o motor ja testado.
"""

import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path


APPROVED_RE = re.compile(r'^\[aprovado (\d+)/(\d+)\]\s+(\w+)://(\S+)\s+\|\s+([\d.]+)\s+ms(?:\s+\|\s+saída\s+(\S+))?')
OUTPUT_RE = re.compile(r'^saída:\s+(.+)$')
TESTED_RE = re.compile(r'^\[teste\]\s+(\d+)\s+testados')


def resource_base():
    """Pasta dos recursos (icone), funcionando congelado ou nao."""
    if getattr(sys, 'frozen', False):
        return Path(getattr(sys, '_MEIPASS', Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def run_engine():
    """Executa o motor real no processo atual (chamado com --engine)."""
    try:
        sys.stdout.reconfigure(line_buffering=True, errors='replace')
    except (AttributeError, ValueError):
        pass
    args = sys.argv[sys.argv.index('--engine') + 1:]
    sys.argv = ['gerador_proxy'] + args
    import gerador_proxy
    raise SystemExit(gerador_proxy.main())


def engine_command(options):
    """Monta o comando do motor para o subprocesso, funcionando congelado ou nao."""
    if getattr(sys, 'frozen', False):
        command = [sys.executable, '--engine']
    else:
        command = [sys.executable, os.path.abspath(__file__), '--engine']
    command += ['--protocolo', options['protocolo']]
    command += ['--latencia', str(options['latencia'])]
    command += ['--quantidade', str(options['quantidade'])]
    command += ['--conexoes', str(options['conexoes'])]
    command += ['--confirmacoes', str(options['confirmacoes'])]
    command += ['--paises', options['paises']]
    command += ['--busca', options['busca']]
    command += ['--modo', options['modo']]
    if options.get('permitir_saida_repetida'):
        command += ['--permitir-saida-repetida']
    if options.get('alvo'):
        command += ['--alvo', options['alvo']]
        if options.get('contem'):
            command += ['--contem', options['contem']]
    if options.get('saida'):
        command += ['--saida', options['saida']]
    return command


def run_gui():
    import tkinter
    import tkinter.font as tkfont
    import customtkinter as ctk

    ctk.set_appearance_mode('dark')
    ctk.set_default_color_theme('dark-blue')

    # ------------------------------------------------------------------ paleta
    # uma rampa grafite neutra para toda superficie; o menta da marca e o unico
    # acento (figura de aprovados, barra de meta, acao principal, ponto de sinal)
    DEEP = '#0f0f10'          # coluna de controles
    PAGE = '#141415'          # fundo do painel de leitura
    CARD = '#19191b'          # lista de aprovados
    WELL = '#101012'          # log do motor (rebaixado)
    INPUT = '#1c1c1e'
    INPUT_EDGE = '#2b2b2f'
    RAISED = '#232325'
    RAISED_HOVER = '#2c2c2f'
    OFF_FILL = '#1a1a1c'      # controle desabilitado
    HAIRLINE = '#26262a'      # fio sobre a pagina
    HAIRLINE_DEEP = '#212124'  # fio sobre a coluna de controles
    INK = '#ededed'           # texto primario
    INK_2 = '#a1a1a6'         # texto secundario
    INK_3 = '#85858b'         # texto mudo, metadados
    ACCENT = '#8fe3b0'
    ACCENT_HOVER = '#7ed19d'
    ACCENT_INK = '#07130c'
    DANGER = '#e5484d'
    DOT_OFF = '#4a4a50'

    # ------------------------------------------------------------------ medidas
    COL_PAD = 24
    SECTION_GAP = 20
    FIELD_GAP = 12
    CTRL_H = 36
    RADIUS = 8
    CARD_RADIUS = 12
    SIDE_W = 368

    APP_TITLE = 'ARES Proxy — coletor e validador de proxies'

    app = ctk.CTk()
    app.title(APP_TITLE)
    app.configure(fg_color=PAGE)
    win_w = min(1180, max(1020, app.winfo_screenwidth() - 80))
    win_h = min(830, max(700, app.winfo_screenheight() - 120))
    app.geometry(f'{win_w}x{win_h}')
    app.minsize(1020, 700)
    app.grid_columnconfigure(0, weight=0)
    app.grid_columnconfigure(1, weight=1)
    app.grid_rowconfigure(0, weight=1)

    base = resource_base()
    try:
        if sys.platform == 'win32' and (base / 'ares_proxy.ico').exists():
            app.iconbitmap(str(base / 'ares_proxy.ico'))
    except Exception:
        pass
    try:
        if (base / 'ares_proxy.png').exists():
            app.iconphoto(True, tkinter.PhotoImage(file=str(base / 'ares_proxy.png')))
    except Exception:
        pass

    families = set(tkfont.families())
    UI = 'Segoe UI' if 'Segoe UI' in families else None
    UI_SEMI = 'Segoe UI Semibold' if 'Segoe UI Semibold' in families else None
    MONO = next((name for name in ('Cascadia Mono', 'Consolas', 'Lucida Console', 'Courier New')
                 if name in families), None)

    def style_font(size, mono=False, emphasis=False):
        """Uma familia de interface e uma mono para figuras e metadados."""
        options = {'size': size, 'weight': 'normal'}
        if mono:
            if MONO:
                options['family'] = MONO
            if emphasis:
                options['weight'] = 'bold'
        else:
            if UI:
                options['family'] = UI
            if emphasis:
                if UI_SEMI:
                    options['family'] = UI_SEMI
                else:
                    options['weight'] = 'bold'
        return ctk.CTkFont(**options)

    def label(parent, text, size=13, color=INK_2, mono=False, emphasis=False,
              anchor='w', height=None, **kwargs):
        return ctk.CTkLabel(parent, text=text, font=style_font(size, mono=mono, emphasis=emphasis),
                            text_color=color, anchor=anchor,
                            height=height if height is not None else max(16, int(size * 1.45)),
                            **kwargs)

    def hairline(parent, color=HAIRLINE_DEEP):
        # tkinter.Frame nativo: o CTkFrame arredonda a altura para par e um fio de
        # 1px desapareceria
        return tkinter.Frame(parent, height=1, bg=color, highlightthickness=0, borderwidth=0)

    def section(parent, text, meta=None, line=HAIRLINE):
        """Titulo de grupo: uma label curta e um fio de 1px, como marca de painel."""
        row = ctk.CTkFrame(parent, fg_color='transparent', corner_radius=0)
        row.grid_columnconfigure(1, weight=1)
        label(row, text, size=12, color=INK_3, height=16).grid(row=0, column=0, sticky='w')
        hairline(row, line).grid(row=0, column=1, sticky='ew', padx=(8, 0), pady=(0, 0))
        meta_label = None
        if meta is not None:
            meta_label = label(row, meta, size=12, color=INK_3, mono=True, anchor='e', height=16)
            meta_label.grid(row=0, column=2, sticky='e', padx=(8, 0))
        return row, meta_label

    def focus_ring(widget):
        widget.bind('<FocusIn>', lambda _event: widget.configure(border_color=ACCENT))
        widget.bind('<FocusOut>', lambda _event: widget.configure(border_color=INPUT_EDGE))

    def selection_color(widget):
        """Selecao de texto na cor da casa, nao o azul padrao do Tk."""
        try:
            if hasattr(widget, '_textbox'):
                widget._textbox.configure(selectbackground='#2c4a3b', selectforeground=INK,
                                          inactiveselectbackground='#22262a')
            elif hasattr(widget, '_entry'):
                widget._entry.configure(selectbackground='#2c4a3b', selectforeground=INK)
        except Exception:
            pass

    def entry(parent, value='', placeholder='', mono=True):
        widget = ctk.CTkEntry(parent, height=CTRL_H, corner_radius=RADIUS, border_width=1,
                              fg_color=INPUT, border_color=INPUT_EDGE, text_color=INK,
                              placeholder_text_color=INK_3,
                              placeholder_text=placeholder or None,
                              font=style_font(13, mono=mono))
        if value != '':
            widget.insert(0, str(value))
        focus_ring(widget)
        selection_color(widget)
        return widget

    def field(parent, row, column, text, value='', placeholder='', caption='',
              mono=True, padx=(COL_PAD, COL_PAD), pady=(0, 0), columnspan=1):
        wrap = ctk.CTkFrame(parent, fg_color='transparent', corner_radius=0)
        wrap.grid(row=row, column=column, columnspan=columnspan, sticky='ew', padx=padx, pady=pady)
        wrap.grid_columnconfigure(0, weight=1)
        label(wrap, text, size=13, color=INK_2, height=16).grid(
            row=0, column=0, sticky='w')
        line = 1
        if caption:
            label(wrap, caption, size=12, color=INK_3, height=16).grid(
                row=line, column=0, sticky='w', pady=(2, 0))
            line += 1
        widget = entry(wrap, value=value, placeholder=placeholder, mono=mono)
        widget.grid(row=line, column=0, sticky='ew', pady=(4 if not caption else 2, 0))
        return widget

    def segmented(parent, row, column, text, values, default, padx, columnspan=1):
        wrap = ctk.CTkFrame(parent, fg_color='transparent', corner_radius=0)
        wrap.grid(row=row, column=column, columnspan=columnspan, sticky='ew', padx=padx)
        wrap.grid_columnconfigure(0, weight=1)
        label(wrap, text, size=13, color=INK_2, height=16).grid(row=0, column=0, sticky='w')
        widget = ctk.CTkSegmentedButton(wrap, values=values, height=CTRL_H, corner_radius=RADIUS,
                                        border_width=2, fg_color='#1a1a1d',
                                        selected_color='#303035', selected_hover_color='#38383e',
                                        unselected_color='#1a1a1d', unselected_hover_color='#232327',
                                        text_color=INK, font=style_font(13))
        widget.set(default)
        widget.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        return widget

    state = {
        'proc': None, 'running': False, 'stopped': False, 'output': None,
        'approved': 0, 'approved_rows': False,
    }
    ui_queue = queue.Queue()
    COL_HALF = COL_PAD - 6

    # ------------------------------------------------- coluna de controles
    side = ctk.CTkFrame(app, width=SIDE_W, fg_color=DEEP, corner_radius=0)
    side.grid(row=0, column=0, sticky='nsew')
    side.grid_propagate(False)
    side.grid_columnconfigure(0, weight=1)
    side.grid_rowconfigure(1, weight=1)

    brand = ctk.CTkFrame(side, fg_color='transparent', corner_radius=0)
    brand.grid(row=0, column=0, sticky='ew', padx=COL_PAD, pady=(COL_PAD, 16))
    brand.grid_columnconfigure(0, weight=1)
    label(brand, 'ARES Proxy', size=18, color=INK, emphasis=True, height=24).grid(row=0, column=0, sticky='w')
    label(brand, 'coletor e validador de proxies', size=13, color=INK_3, height=18).grid(
        row=1, column=0, sticky='w', pady=(4, 0))

    form = ctk.CTkScrollableFrame(side, fg_color=DEEP, corner_radius=0, border_width=0,
                                  scrollbar_fg_color=DEEP, scrollbar_button_color='#2a2a2d',
                                  scrollbar_button_hover_color='#3b3b42')
    form.grid(row=1, column=0, sticky='nsew')
    form.grid_columnconfigure(0, weight=1, uniform='campo')
    form.grid_columnconfigure(1, weight=1, uniform='campo')

    rowi = 0
    head_row, _ = section(form, 'Conexão', line=HAIRLINE_DEEP)
    head_row.grid(row=rowi, column=0, columnspan=2, sticky='ew', padx=(COL_PAD, COL_PAD), pady=(0, 8))
    rowi += 1
    protocolo = segmented(form, rowi, 0, 'Protocolo', ['HTTP', 'SOCKS4', 'SOCKS5'], 'HTTP',
                          padx=(COL_PAD, COL_PAD), columnspan=2)
    rowi += 1
    paises = segmented(form, rowi, 0, 'Países', ['Todos', 'Brasil'], 'Todos', padx=(COL_PAD, COL_HALF))
    busca = segmented(form, rowi, 1, 'Busca', ['Ampla', 'Normal'], 'Ampla', padx=(COL_HALF, COL_PAD))
    rowi += 1

    head_row, _ = section(form, 'Coleta', line=HAIRLINE_DEEP)
    head_row.grid(row=rowi, column=0, columnspan=2, sticky='ew', padx=(COL_PAD, COL_PAD), pady=(SECTION_GAP, 8))
    rowi += 1
    latencia = field(form, rowi, 0, 'Latência máxima', value=3000, caption='em ms',
                     padx=(COL_PAD, COL_HALF))
    quantidade = field(form, rowi, 1, 'Meta de aprovados', value=50, caption='salvos em TXT',
                       padx=(COL_HALF, COL_PAD))
    rowi += 1
    conexoes = field(form, rowi, 0, 'Conexões simultâneas', value=120, caption='máx 200',
                     padx=(COL_PAD, COL_HALF), pady=(FIELD_GAP, 0))
    confirmacoes = field(form, rowi, 1, 'Confirmações', value=2, caption='mín 2 por proxy',
                         padx=(COL_HALF, COL_PAD), pady=(FIELD_GAP, 0))
    rowi += 1

    switch_row = ctk.CTkFrame(form, fg_color='transparent', corner_radius=0)
    switch_row.grid(row=rowi, column=0, columnspan=2, sticky='ew', padx=(COL_PAD, COL_PAD),
                    pady=(FIELD_GAP, 0))
    switch_row.grid_columnconfigure(0, weight=1)
    repetir = ctk.CTkSwitch(switch_row, text='Permitir saída repetida', font=style_font(13),
                            text_color=INK_2, fg_color='#2a2a2e', progress_color=ACCENT,
                            button_color=INK, button_hover_color='#ffffff',
                            switch_width=40, switch_height=20, corner_radius=10, height=24)
    repetir.select()
    repetir.grid(row=0, column=0, sticky='w')
    label(form, 'mais volume, o mesmo IP de saída pode repetir', size=12, color=INK_3,
          height=16).grid(row=rowi + 1, column=0, columnspan=2, sticky='w',
                          padx=(COL_PAD, COL_PAD), pady=(2, 0))
    rowi += 2

    head_row, _ = section(form, 'Verificação opcional', line=HAIRLINE_DEEP)
    head_row.grid(row=rowi, column=0, columnspan=2, sticky='ew', padx=(COL_PAD, COL_PAD),
                  pady=(SECTION_GAP, 8))
    rowi += 1
    alvo = field(form, rowi, 0, 'Alvo (URL que o proxy precisa acessar)', mono=False,
                 placeholder='https://exemplo.com/', columnspan=2)
    rowi += 1
    contem = field(form, rowi, 0, 'Texto obrigatório na resposta', mono=False,
                   placeholder='opcional', columnspan=2, pady=(FIELD_GAP, 8))
    rowi += 1

    # rodape fixo da coluna de controles: acao principal, secundaria e atalhos
    foot = ctk.CTkFrame(side, fg_color=DEEP, corner_radius=0)
    foot.grid(row=2, column=0, sticky='ew')
    foot.grid_columnconfigure(0, weight=1)
    hairline(foot, HAIRLINE_DEEP).grid(row=0, column=0, sticky='ew')

    actions = ctk.CTkFrame(foot, fg_color='transparent', corner_radius=0)
    actions.grid(row=1, column=0, sticky='ew', padx=COL_PAD, pady=(16, 0))
    actions.grid_columnconfigure(0, weight=1)
    start_btn = ctk.CTkButton(actions, text='Iniciar', height=40, corner_radius=RADIUS,
                              font=style_font(14, emphasis=True), fg_color=ACCENT,
                              hover_color=ACCENT_HOVER, text_color=ACCENT_INK,
                              text_color_disabled=INK_3)
    start_btn.grid(row=0, column=0, sticky='ew', padx=(0, 8))
    stop_btn = ctk.CTkButton(actions, text='Parar', width=88, height=40, corner_radius=RADIUS,
                             font=style_font(14), fg_color=OFF_FILL, hover_color=OFF_FILL,
                             border_width=1, border_color=HAIRLINE_DEEP, text_color=INK,
                             text_color_disabled=INK_3, state='disabled')
    stop_btn.grid(row=0, column=1, sticky='e')

    keys = ctk.CTkFrame(foot, fg_color='transparent', corner_radius=0)
    keys.grid(row=2, column=0, sticky='w', padx=COL_PAD, pady=(12, COL_PAD))

    def keycap(text):
        return ctk.CTkLabel(keys, text=text, font=style_font(11, mono=True), text_color=INK_3,
                            fg_color='#1a1a1c', corner_radius=4, border_width=1,
                            border_color=HAIRLINE_DEEP, height=20, width=len(text) * 7 + 14)

    keycap('Enter').grid(row=0, column=0)
    label(keys, 'inicia', size=12, color=INK_3, height=16).grid(row=0, column=1, padx=(6, 12))
    keycap('Esc').grid(row=0, column=2)
    label(keys, 'para', size=12, color=INK_3, height=16).grid(row=0, column=3, padx=(6, 0))

    # ------------------------------------------------- painel de leitura
    main = ctk.CTkFrame(app, fg_color=PAGE, corner_radius=0)
    main.grid(row=0, column=1, sticky='nsew')
    main.grid_columnconfigure(0, weight=1)
    main.grid_rowconfigure(3, weight=3)
    main.grid_rowconfigure(5, weight=2)

    head = ctk.CTkFrame(main, fg_color='transparent', corner_radius=0)
    head.grid(row=0, column=0, sticky='ew', padx=COL_PAD, pady=(COL_PAD, 16))
    head.grid_columnconfigure(0, weight=1)

    counter_block = ctk.CTkFrame(head, fg_color='transparent', corner_radius=0)
    counter_block.grid(row=0, column=0, sticky='w')
    counter = label(counter_block, '0', size=36, color=ACCENT, mono=True, height=48)
    counter.grid(row=0, column=0, sticky='sw')
    goal_label = label(counter_block, 'de 50', size=18, color=INK_3, mono=True, height=26)
    goal_label.grid(row=0, column=1, sticky='sw', padx=(12, 0), pady=(0, 8))
    label(counter_block, 'aprovados', size=13, color=INK_2, height=18).grid(
        row=1, column=0, columnspan=2, sticky='w', pady=(2, 0))

    file_block = ctk.CTkFrame(head, fg_color='transparent', corner_radius=0)
    file_block.grid(row=0, column=1, sticky='ne')
    label(file_block, 'arquivo de saída', size=12, color=INK_3, anchor='e', height=16).grid(
        row=0, column=0, sticky='e')
    file_label = label(file_block, 'definido ao iniciar', size=12, color=INK_2, mono=True,
                       anchor='e', height=18)
    file_label.grid(row=1, column=0, sticky='e', pady=(4, 0))

    progress = ctk.CTkProgressBar(main, height=4, corner_radius=2, fg_color=RAISED,
                                  progress_color=ACCENT)
    progress.set(0)
    progress.grid(row=1, column=0, sticky='ew', padx=COL_PAD, pady=(0, 20))

    approved_head, tested_label = section(main, 'Aprovados', meta='0 testados')
    approved_head.grid(row=2, column=0, sticky='ew', padx=COL_PAD, pady=(0, 8))

    approved_box = ctk.CTkTextbox(main, fg_color=CARD, border_width=1, border_color=HAIRLINE,
                                  corner_radius=CARD_RADIUS, text_color=INK,
                                  font=style_font(12, mono=True), padx=16, pady=12,
                                  spacing1=2, spacing3=4, wrap='none', height=120,
                                  scrollbar_button_color='#3a3a40',
                                  scrollbar_button_hover_color='#4a4a52')
    approved_box.grid(row=3, column=0, sticky='nsew', padx=COL_PAD)
    approved_box.configure(state='disabled')
    selection_color(approved_box)
    for tag, color in (('head', INK_3), ('proto', INK_3), ('addr', INK), ('lat', INK_2),
                       ('exit', INK_3)):
        approved_box.tag_config(tag, foreground=color)
    approved_empty = label(approved_box, 'Nenhum proxy aprovado ainda', size=13, color=INK_3,
                           height=18, fg_color=CARD)
    approved_empty.place(x=16, y=12)

    log_head, _ = section(main, 'Log do motor')
    log_head.grid(row=4, column=0, sticky='ew', padx=COL_PAD, pady=(16, 8))

    log_box = ctk.CTkTextbox(main, fg_color=WELL, border_width=1, border_color=HAIRLINE,
                             corner_radius=CARD_RADIUS, text_color=INK_3,
                             font=style_font(11, mono=True), padx=16, pady=12,
                             spacing1=1, spacing3=2, wrap='none', height=120,
                             scrollbar_button_color='#32323a',
                             scrollbar_button_hover_color='#43434c')
    log_box.grid(row=5, column=0, sticky='nsew', padx=COL_PAD)
    log_box.configure(state='disabled')
    selection_color(log_box)
    log_empty = label(log_box, 'Aguardando início', size=12, color=INK_3, mono=True,
                      height=16, fg_color=WELL)
    log_empty.place(x=16, y=12)

    hairline(main, HAIRLINE).grid(row=6, column=0, sticky='ew')

    statusbar = ctk.CTkFrame(main, fg_color='transparent', corner_radius=0)
    statusbar.grid(row=7, column=0, sticky='ew', padx=COL_PAD, pady=(16, COL_PAD))
    statusbar.grid_columnconfigure(1, weight=1)
    dot = ctk.CTkFrame(statusbar, width=8, height=8, corner_radius=4, fg_color=DOT_OFF)
    dot.grid(row=0, column=0, padx=(0, 12), sticky='w')
    status = label(statusbar, 'Parado', size=13, color=INK_2, height=20)
    status.grid(row=0, column=1, sticky='w')
    open_btn = ctk.CTkButton(statusbar, text='Abrir pasta de saída', width=176, height=36,
                             corner_radius=RADIUS, font=style_font(13), fg_color=OFF_FILL,
                             hover_color=OFF_FILL, border_width=1, border_color=HAIRLINE,
                             text_color=INK, text_color_disabled=INK_3, state='disabled')
    open_btn.grid(row=0, column=2, sticky='e')

    # ------------------------------------------------------------ estado e log
    PROTO_W, ADDR_W, LAT_W = 9, 28, 11
    tones = {'idle': DOT_OFF, 'live': ACCENT, 'error': DANGER}

    def set_status(text, tone='idle'):
        status.configure(text=text, text_color=DANGER if tone == 'error' else INK_2)
        dot.configure(fg_color=tones.get(tone, DOT_OFF))

    def set_start_enabled(enabled):
        if enabled:
            start_btn.configure(state='normal', fg_color=ACCENT, hover_color=ACCENT_HOVER)
        else:
            start_btn.configure(state='disabled', fg_color=OFF_FILL, hover_color=OFF_FILL)

    def set_stop_enabled(enabled):
        if enabled:
            stop_btn.configure(state='normal', fg_color=RAISED, hover_color=RAISED_HOVER)
        else:
            stop_btn.configure(state='disabled', fg_color=OFF_FILL, hover_color=OFF_FILL)

    def set_open_enabled(enabled):
        if enabled:
            open_btn.configure(state='normal', fg_color=RAISED, hover_color=RAISED_HOVER)
        else:
            open_btn.configure(state='disabled', fg_color=OFF_FILL, hover_color=OFF_FILL)

    def clear_box(box):
        box.configure(state='normal')
        box.delete('1.0', 'end')
        box.configure(state='disabled')

    def append_log(text):
        if log_empty.winfo_ismapped():
            log_empty.place_forget()
        log_box.configure(state='normal')
        log_box.insert('end', text + '\n')
        log_box.see('end')
        log_box.configure(state='disabled')

    def set_counter(done, goal):
        counter.configure(text=str(done))
        goal_label.configure(text=f'de {goal}')
        progress.configure(progress_color=ACCENT if done else RAISED)
        try:
            progress.set(max(0.0, min(1.0, done / max(1, goal))))
        except (ValueError, ZeroDivisionError):
            pass

    def approved_header_line():
        return (f'{"protocolo":<{PROTO_W}}{"endereço":<{ADDR_W}}'
                f'{"latência":>{LAT_W}}   saída')

    def add_approved(proto, addr, latency, exit_ip):
        approved_box.configure(state='normal')
        if not state['approved_rows']:
            state['approved_rows'] = True
            if approved_empty.winfo_ismapped():
                approved_empty.place_forget()
            approved_box.insert('end', approved_header_line() + '\n', 'head')
        approved_box.insert('end', f'{proto:<{PROTO_W}}', 'proto')
        approved_box.insert('end', f'{addr:<{ADDR_W}}', 'addr')
        approved_box.insert('end', f'{latency:>{LAT_W - 3}.0f} ms', 'lat')
        approved_box.insert('end', (f'   {exit_ip}' if exit_ip else '') + '\n', 'exit')
        approved_box.see('end')
        approved_box.configure(state='disabled')
        state['approved'] += 1

    def reset_readout(goal):
        state['approved'] = 0
        state['approved_rows'] = False
        clear_box(approved_box)
        approved_empty.place(x=16, y=12)
        clear_box(log_box)
        log_empty.place(x=16, y=12)
        tested_label.configure(text='0 testados')
        set_counter(0, goal)

    def current_goal():
        try:
            return int(quantidade.get().strip())
        except (TypeError, ValueError):
            return None

    def refresh_goal(_event=None):
        if state['running']:
            return
        goal = current_goal()
        if goal:
            goal_label.configure(text=f'de {goal}')

    quantidade.bind('<KeyRelease>', refresh_goal)

    def open_folder():
        if not state['output']:
            return
        folder = str(Path(state['output']).resolve().parent)
        try:
            if sys.platform == 'win32':
                os.startfile(folder)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', folder])
            else:
                subprocess.Popen(['xdg-open', folder])
        except OSError:
            pass

    def collect_options():
        proto = {'HTTP': 'http', 'SOCKS4': 'socks4', 'SOCKS5': 'socks5'}[protocolo.get()]
        pais = 'br' if paises.get() == 'Brasil' else 'todos'
        bu = 'ampla' if busca.get() == 'Ampla' else 'normal'

        def to_int(widget, name, lo, hi):
            raw = widget.get().strip()
            try:
                value = int(raw)
            except ValueError:
                raise ValueError(f'{name}: use um número entre {lo} e {hi}') from None
            if not lo <= value <= hi:
                raise ValueError(f'{name}: use um número entre {lo} e {hi}')
            return value

        options = {
            'protocolo': proto,
            'paises': pais,
            'busca': bu,
            'modo': 'completo',
            'latencia': to_int(latencia, 'Latência máxima', 50, 60000),
            'quantidade': to_int(quantidade, 'Meta de aprovados', 1, 100000),
            'conexoes': to_int(conexoes, 'Conexões simultâneas', 1, 200),
            'confirmacoes': to_int(confirmacoes, 'Confirmações por proxy', 2, 10),
            'permitir_saida_repetida': bool(repetir.get()),
        }
        alvo_value = alvo.get().strip()
        if alvo_value:
            options['alvo'] = alvo_value
            contem_value = contem.get().strip()
            if contem_value:
                options['contem'] = contem_value
        return options

    def reader_thread(proc):
        for line in iter(proc.stdout.readline, ''):
            ui_queue.put(('line', line.rstrip('\n')))
        proc.stdout.close()
        ui_queue.put(('done', proc.wait()))

    def start():
        if state['running']:
            return
        try:
            options = collect_options()
        except ValueError as exc:
            set_status(str(exc), 'error')
            return
        stamp = time.strftime('%Y%m%d_%H%M%S')
        out = Path.cwd() / f'proxies_{options["protocolo"]}_{stamp}.txt'
        options['saida'] = str(out)
        state['output'] = str(out)
        state['stopped'] = False

        set_status('coletando fontes e validando', 'live')
        reset_readout(options['quantidade'])
        file_label.configure(text=out.name)

        env = dict(os.environ, PYTHONUNBUFFERED='1')
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        proc = subprocess.Popen(engine_command(options), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1,
                                env=env, creationflags=flags)
        state['proc'] = proc
        state['running'] = True
        set_start_enabled(False)
        set_stop_enabled(True)
        set_open_enabled(False)
        threading.Thread(target=reader_thread, args=(proc,), daemon=True).start()

    def stop():
        proc = state['proc']
        if proc and proc.poll() is None:
            state['stopped'] = True
            proc.terminate()
            set_status('interrompido, parciais salvas', 'idle')

    def finish(code):
        state['running'] = False
        set_start_enabled(True)
        set_stop_enabled(False)
        if state['output'] and Path(state['output']).exists():
            set_open_enabled(True)
        if state['stopped']:
            set_status('interrompido, parciais salvas', 'idle')
        elif code == 0:
            set_status('concluído, meta atingida', 'live')
        elif code == 2:
            set_status('encerrado antes da meta, candidatos esgotados', 'idle')
        else:
            set_status(f'erro no motor, código {code}, veja o log', 'error')

    def pump():
        try:
            while True:
                kind, payload = ui_queue.get_nowait()
                if kind == 'done':
                    finish(payload)
                    continue
                line = payload
                append_log(line)
                match = APPROVED_RE.match(line)
                if match:
                    done, goal, proto, addr, ms = (match.group(1), match.group(2),
                                                   match.group(3), match.group(4), match.group(5))
                    exit_ip = match.group(6) or ''
                    add_approved(proto, addr, float(ms), exit_ip)
                    set_counter(int(done), int(goal))
                    continue
                match = OUTPUT_RE.match(line)
                if match:
                    state['output'] = match.group(1).strip()
                    file_label.configure(text=Path(state['output']).name)
                    continue
                match = TESTED_RE.match(line)
                if match:
                    tested_label.configure(text=f'{int(match.group(1)):,} testados'.replace(',', '.'))
        except queue.Empty:
            pass
        app.after(100, pump)

    start_btn.configure(command=start)
    stop_btn.configure(command=stop)
    open_btn.configure(command=open_folder)
    app.bind('<Return>', lambda _event: start())
    app.bind('<KP_Enter>', lambda _event: start())
    app.bind('<Escape>', lambda _event: stop())
    set_counter(0, current_goal() or 50)
    refresh_goal()

    def sync_form_scrollbar(_event=None):
        """Mostra a barra de rolagem da coluna de controles so quando o formulario nao cabe."""
        try:
            bar = form._scrollbar
            if form.winfo_reqheight() > form._parent_canvas.winfo_height() + 2:
                bar.grid()
            else:
                bar.grid_remove()
        except Exception:
            pass

    form._parent_canvas.bind('<Configure>', sync_form_scrollbar, add=True)
    app.after(60, sync_form_scrollbar)

    def on_close():
        proc = state['proc']
        if proc and proc.poll() is None:
            proc.terminate()
        app.destroy()

    app.protocol('WM_DELETE_WINDOW', on_close)
    app.after(100, pump)
    app.mainloop()


if __name__ == '__main__':
    if '--engine' in sys.argv:
        run_engine()
    else:
        run_gui()
