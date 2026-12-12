"""ARES PROXY - interface grafica para o coletor/validador de proxies.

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
from pathlib import Path


APPROVED_RE = re.compile(r'^\[aprovado (\d+)/(\d+)\]\s+(\w+)://(\S+)\s+\|\s+([\d.]+)\s+ms(?:\s+\|\s+saída\s+(\S+))?')
OUTPUT_RE = re.compile(r'^saída:\s+(.+)$')
TESTED_RE = re.compile(r'^\[teste\]\s+(\d+)\s+testados')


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
    import customtkinter as ctk

    ctk.set_appearance_mode('dark')
    ctk.set_default_color_theme('dark-blue')

    ACCENT = '#8fe3b0'
    ACCENT_INK = '#07130c'
    BG = '#0d100f'
    PANEL = '#141a18'
    CARD = '#1b2320'
    MUTE = '#7d8a84'
    CRIMSON = '#ff5873'

    app = ctk.CTk()
    app.title('ARES PROXY — Coletor & Validador')
    app.geometry('1060x720')
    app.minsize(960, 640)
    app.configure(fg_color=BG)
    app.grid_columnconfigure(0, weight=0)
    app.grid_columnconfigure(1, weight=1)
    app.grid_rowconfigure(0, weight=1)

    state = {'proc': None, 'reader': None, 'output': None, 'running': False}
    ui_queue = queue.Queue()

    # ---------------- painel de controles (esquerda) ----------------
    side = ctk.CTkScrollableFrame(app, width=340, fg_color=PANEL, corner_radius=0)
    side.grid(row=0, column=0, sticky='nsew')

    ctk.CTkLabel(side, text='ARES  PROXY', font=ctk.CTkFont(size=26, weight='bold'),
                 text_color=ACCENT).pack(anchor='w', padx=22, pady=(22, 2))
    ctk.CTkLabel(side, text='coleta • valida • exporta', font=ctk.CTkFont(size=12),
                 text_color=MUTE).pack(anchor='w', padx=22, pady=(0, 18))

    def field_label(text):
        ctk.CTkLabel(side, text=text, font=ctk.CTkFont(size=12, weight='bold'),
                     text_color=MUTE).pack(anchor='w', padx=22, pady=(12, 4))

    field_label('PROTOCOLO')
    protocolo = ctk.CTkSegmentedButton(side, values=['HTTP', 'SOCKS4', 'SOCKS5'],
                                       selected_color=ACCENT, selected_hover_color=ACCENT,
                                       unselected_color=CARD, text_color='#e7efe9',
                                       fg_color=CARD)
    protocolo.set('HTTP')
    protocolo.pack(fill='x', padx=22)

    field_label('PAÍSES')
    paises = ctk.CTkSegmentedButton(side, values=['Todos', 'Brasil'],
                                    selected_color=ACCENT, selected_hover_color=ACCENT,
                                    unselected_color=CARD, text_color='#e7efe9', fg_color=CARD)
    paises.set('Todos')
    paises.pack(fill='x', padx=22)

    field_label('BUSCA')
    busca = ctk.CTkSegmentedButton(side, values=['Ampla', 'Normal'],
                                   selected_color=ACCENT, selected_hover_color=ACCENT,
                                   unselected_color=CARD, text_color='#e7efe9', fg_color=CARD)
    busca.set('Ampla')
    busca.pack(fill='x', padx=22)

    def number_row(label, default):
        field_label(label)
        entry = ctk.CTkEntry(side, fg_color=CARD, border_color=CARD, text_color='#e7efe9')
        entry.insert(0, str(default))
        entry.pack(fill='x', padx=22)
        return entry

    latencia = number_row('LATÊNCIA MÁX (ms)  —  maior = mais aprovados', 3000)
    quantidade = number_row('QUANTIDADE (meta)', 50)
    conexoes = number_row('CONEXÕES SIMULTÂNEAS (máx 200)', 120)
    confirmacoes = number_row('CONFIRMAÇÕES POR PROXY (mín 2)', 2)

    repetir = ctk.CTkSwitch(side, text='Permitir saída repetida (mais volume)',
                            progress_color=ACCENT, text_color='#e7efe9')
    repetir.select()
    repetir.pack(anchor='w', padx=22, pady=(16, 4))

    field_label('ALVO OPCIONAL (URL que o proxy precisa acessar)')
    alvo = ctk.CTkEntry(side, fg_color=CARD, border_color=CARD, text_color='#e7efe9',
                        placeholder_text='https://exemplo.com/')
    alvo.pack(fill='x', padx=22)
    field_label('TEXTO OBRIGATÓRIO NA RESPOSTA (exige alvo)')
    contem = ctk.CTkEntry(side, fg_color=CARD, border_color=CARD, text_color='#e7efe9',
                          placeholder_text='opcional')
    contem.pack(fill='x', padx=22, pady=(0, 18))

    # ---------------- painel principal (direita) ----------------
    main = ctk.CTkFrame(app, fg_color=BG, corner_radius=0)
    main.grid(row=0, column=1, sticky='nsew', padx=0, pady=0)
    main.grid_columnconfigure(0, weight=1)
    main.grid_rowconfigure(3, weight=1)
    main.grid_rowconfigure(5, weight=1)

    header = ctk.CTkFrame(main, fg_color=BG)
    header.grid(row=0, column=0, sticky='ew', padx=24, pady=(22, 6))
    header.grid_columnconfigure(0, weight=1)

    counter = ctk.CTkLabel(header, text='0 / 0', font=ctk.CTkFont(size=44, weight='bold'),
                           text_color=ACCENT)
    counter.grid(row=0, column=0, sticky='w')
    sub = ctk.CTkLabel(header, text='aprovados', font=ctk.CTkFont(size=14), text_color=MUTE)
    sub.grid(row=1, column=0, sticky='w')

    start_btn = ctk.CTkButton(header, text='▶  Iniciar', font=ctk.CTkFont(size=15, weight='bold'),
                              fg_color=ACCENT, text_color=ACCENT_INK, hover_color='#7bd3a0',
                              width=130, height=42)
    start_btn.grid(row=0, column=1, rowspan=2, padx=(10, 6))
    stop_btn = ctk.CTkButton(header, text='■  Parar', font=ctk.CTkFont(size=15, weight='bold'),
                             fg_color=CARD, text_color=CRIMSON, hover_color='#242e2a',
                             width=110, height=42, state='disabled')
    stop_btn.grid(row=0, column=2, rowspan=2)

    progress = ctk.CTkProgressBar(main, progress_color=ACCENT, fg_color=CARD, height=8)
    progress.set(0)
    progress.grid(row=1, column=0, sticky='ew', padx=24, pady=(4, 14))

    ctk.CTkLabel(main, text='APROVADOS', font=ctk.CTkFont(size=12, weight='bold'),
                 text_color=MUTE).grid(row=2, column=0, sticky='w', padx=24)
    approved_box = ctk.CTkTextbox(main, fg_color=PANEL, text_color='#d7f2e2',
                                  font=ctk.CTkFont(family='Consolas', size=13), corner_radius=10)
    approved_box.grid(row=3, column=0, sticky='nsew', padx=24, pady=(4, 10))
    approved_box.configure(state='disabled')

    ctk.CTkLabel(main, text='LOG', font=ctk.CTkFont(size=12, weight='bold'),
                 text_color=MUTE).grid(row=4, column=0, sticky='w', padx=24)
    log_box = ctk.CTkTextbox(main, fg_color='#0b0e0d', text_color=MUTE,
                             font=ctk.CTkFont(family='Consolas', size=12), corner_radius=10)
    log_box.grid(row=5, column=0, sticky='nsew', padx=24, pady=(4, 10))
    log_box.configure(state='disabled')

    footer = ctk.CTkFrame(main, fg_color=BG)
    footer.grid(row=6, column=0, sticky='ew', padx=24, pady=(0, 18))
    footer.grid_columnconfigure(0, weight=1)
    status = ctk.CTkLabel(footer, text='pronto', text_color=MUTE, font=ctk.CTkFont(size=12))
    status.grid(row=0, column=0, sticky='w')
    open_btn = ctk.CTkButton(footer, text='Abrir pasta de saída', fg_color=CARD,
                             text_color='#e7efe9', hover_color='#242e2a', width=170,
                             state='disabled')
    open_btn.grid(row=0, column=1, sticky='e')

    def append(box, text):
        box.configure(state='normal')
        box.insert('end', text + '\n')
        box.see('end')
        box.configure(state='disabled')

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
    open_btn.configure(command=open_folder)

    def collect_options():
        proto = {'HTTP': 'http', 'SOCKS4': 'socks4', 'SOCKS5': 'socks5'}[protocolo.get()]
        pais = 'br' if paises.get() == 'Brasil' else 'todos'
        bu = 'ampla' if busca.get() == 'Ampla' else 'normal'

        def to_int(entry, name, lo, hi):
            value = int(entry.get().strip())
            if not lo <= value <= hi:
                raise ValueError(f'{name}: use entre {lo} e {hi}')
            return value

        options = {
            'protocolo': proto,
            'paises': pais,
            'busca': bu,
            'modo': 'completo',
            'latencia': to_int(latencia, 'latência', 50, 60000),
            'quantidade': to_int(quantidade, 'quantidade', 1, 100000),
            'conexoes': to_int(conexoes, 'conexões', 1, 200),
            'confirmacoes': to_int(confirmacoes, 'confirmações', 2, 10),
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
            status.configure(text=str(exc), text_color=CRIMSON)
            return
        stamp = __import__('time').strftime('%Y%m%d_%H%M%S')
        out = Path.cwd() / f'proxies_{options["protocolo"]}_{stamp}.txt'
        options['saida'] = str(out)
        state['output'] = str(out)

        for box in (approved_box, log_box):
            box.configure(state='normal')
            box.delete('1.0', 'end')
            box.configure(state='disabled')
        counter.configure(text=f'0 / {options["quantidade"]}')
        progress.set(0)
        status.configure(text='coletando fontes e validando…', text_color=ACCENT)
        open_btn.configure(state='disabled')

        env = dict(os.environ, PYTHONUNBUFFERED='1')
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        proc = subprocess.Popen(engine_command(options), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1,
                                env=env, creationflags=flags)
        state['proc'] = proc
        state['running'] = True
        start_btn.configure(state='disabled')
        stop_btn.configure(state='normal')
        thread = threading.Thread(target=reader_thread, args=(proc,), daemon=True)
        thread.start()

    def stop():
        proc = state['proc']
        if proc and proc.poll() is None:
            proc.terminate()
            status.configure(text='parado pelo usuário — parciais salvos', text_color=MUTE)

    def finish(code):
        state['running'] = False
        start_btn.configure(state='normal')
        stop_btn.configure(state='disabled')
        if state['output'] and Path(state['output']).exists():
            open_btn.configure(state='normal')
        if code == 0:
            status.configure(text='concluído — meta atingida', text_color=ACCENT)
        elif code == 2:
            status.configure(text='encerrado antes da meta (candidatos esgotados)', text_color=MUTE)

    start_btn.configure(command=start)
    stop_btn.configure(command=stop)

    def pump():
        try:
            while True:
                kind, payload = ui_queue.get_nowait()
                if kind == 'done':
                    finish(payload)
                    continue
                line = payload
                append(log_box, line)
                m = APPROVED_RE.match(line)
                if m:
                    done, goal, proto, addr, ms = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
                    exit_ip = m.group(6) or ''
                    counter.configure(text=f'{done} / {goal}')
                    try:
                        progress.set(min(1.0, int(done) / max(1, int(goal))))
                    except ValueError:
                        pass
                    tail = f'  ·  saída {exit_ip}' if exit_ip else ''
                    append(approved_box, f'{proto}://{addr}    {float(ms):7.1f} ms{tail}')
                    continue
                om = OUTPUT_RE.match(line)
                if om:
                    state['output'] = om.group(1).strip()
        except queue.Empty:
            pass
        app.after(120, pump)

    def on_close():
        proc = state['proc']
        if proc and proc.poll() is None:
            proc.terminate()
        app.destroy()

    app.protocol('WM_DELETE_WINDOW', on_close)
    app.after(120, pump)
    app.mainloop()


if __name__ == '__main__':
    if '--engine' in sys.argv:
        run_engine()
    else:
        run_gui()
