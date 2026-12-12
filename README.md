# 🌐 Proxy Generator & Validator — harvest, test and export working proxies

Builds a working proxy pool for you: scrapes 20+ Brazilian and global free-proxy
sources, deduplicates, then validates every candidate with real HTTPS requests — latency
measured end to end, multiple confirmations required, optional target-URL and
response-text checks — and exports only what survives, as `ip:port` lines for your
scraper or as CSV/JSON with latency and status.

Protocols HTTP, SOCKS4 and SOCKS5. Sources can also be local files, TXT/JSON APIs, CIDR
range scanning or your own infrastructure manifest. Approved proxies are remembered in a
history file and temporary failures are retried after a cooldown instead of being
discarded, so repeated runs get better instead of starting from zero.

**CLI:** Python standard library only. **Desktop GUI:** CustomTkinter on Windows.

<p>
<img alt="python" src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white">
<img alt="deps" src="https://img.shields.io/badge/CLI%20dependencies-none-brightgreen">
<img alt="license" src="https://img.shields.io/badge/license-MIT-blue">
<img alt="platform" src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey">
</p>


## ARES Proxy desktop app

[Download ARES Proxy for Windows](https://github.com/hisigma/proxy-generator/releases/download/v1.0.0/ARES-Proxy.exe)

![ARES Proxy desktop interface showing protocol selection, latency controls and validation progress](assets/proxy.png)

The Windows interface lets you choose HTTP, SOCKS4 or SOCKS5, set the latency limit and confirmation count, and follow validation progress. Complete mode combines website sources, public feeds and APIs. You can open the output folder from the interface.

With Python 3.10 or later installed:

    python -m pip install -r requirements.txt
    python ares_proxy.py

To package the desktop app on Windows, run **build_exe.bat**. It writes **dist/ARES Proxy.exe**. See [the desktop guide](LEIA-ME-INTERFACE.txt) for configuration details.

## Why not just scrape a list

Public proxy lists are mostly dead. Downloading one gives you a thousand addresses and
almost none of them answer. This tool inverts the flow: it **tests first**, and only what
survives goes into the output file.

- a proxy must pass **N confirmations** (default 2) before being saved
- latency is measured on a **full HTTPS request**, not a TCP handshake
- optionally require the proxy to reach a **specific target URL** and contain specific text
- approved proxies are remembered, so you do not retest what already works
- temporary failures are retried after a cooldown instead of being discarded forever

## Features

- **Multiple sources**: Brazilian and global public lists, TXT/JSON APIs, local files,
  numeric range scanning (IP:port generation) and your own infrastructure manifest
- **Protocols**: HTTP, SOCKS4, SOCKS5 — with protocol confirmation against alternate
  endpoints when `--busca ampla` is on
- **Concurrency**: up to 40 parallel tests by default, configurable
- **Persistent state**: `--estado` keeps the source database and attempt history;
  `--historico` keeps the approved proxies between runs
- **Target validation**: `--alvo URL --contem texto` only accepts proxies that fetch that
  page and return the expected content
- **Live refresh**: while running, it keeps testing new candidates every
  `--atualizar-minutos` minutes
- **Exports**: one `ip:port` per line (TXT), plus CSV/JSON reports with latency and status
- **Diagnostics**: optional `.jsonl` event log per run for auditing a batch

## Install

Requires **Python 3.10+**. Nothing else:

```bash
python gerador_proxy.py
```

On Windows, `iniciar.bat` does the same.

## Quick start

Collect Brazilian HTTP proxies that answer in under one second:

```bash
python gerador_proxy.py --protocolo http --paises br --latencia 1000 --quantidade 50
```

Only keep proxies that actually load a page you care about, and contain a marker:

```bash
python gerador_proxy.py --protocolo socks5 \
  --alvo "https://example.com/check" --contem "OK" --quantidade 20
```

Test a list you already have, without scraping anything:

```bash
python gerador_proxy.py --modo arquivos --entrada minha-lista.txt --quantidade 100
```

Scan a range numerically instead of scraping:

```bash
python gerador_proxy.py --modo numerico --faixa 200.0.0.0/12 --portas 8080,3128 --candidatos 5000
```

## Main options

| Option | Default | What it does |
|---|---|---|
| `--protocolo` | — | `http`, `socks4` or `socks5` |
| `--modo` | `sites` | candidate source: `sites`, `misto`, `listas`, `numerico`, `arquivos`, `apis`, `dns`, `historico`, `infra` |
| `--paises` | `todos` | `todos` = BR + global sources, `br` = Brazilian sites only |
| `--latencia` | — | max full-HTTPS latency in ms |
| `--quantidade` | — | exact number of unique proxies to save |
| `--conexoes` | `40` | parallel tests |
| `--confirmacoes` | `2` | approvals required before saving a proxy |
| `--alvo` / `--contem` | — | target URL and required text in the response |
| `--saida` | — | output TXT file |
| `--entrada` | — | candidate file (repeatable) |
| `--fonte` | — | extra TXT list URL (repeatable, accepts `{protocol}`) |
| `--api-url` | — | extra TXT/JSON API (repeatable) |
| `--config` | `fontes.json` | JSON describing the sources |
| `--historico` | `historico_proxies.json` | approved proxies kept between runs |
| `--estado` | system temp | source database and attempt history |
| `--busca` | `ampla` | `ampla` also confirms protocols on alternate endpoints |
| `--uma-rodada` | off | stop after testing the current candidates |

Full list: `python gerador_proxy.py --help`.

## Output

| File | Content |
|---|---|
| `--saida` TXT | one `ip:port` per line, ready to feed into any scraper |
| `proxies_<protocol>_<timestamp>.json` | structured report: endpoint, latency, status, confirmations |
| `proxies_<protocol>_<timestamp>.csv` | same data for spreadsheets |
| `.urls.txt` | source URLs that produced candidates |
| `.diagnostico.jsonl` | optional per-event diagnostics |

## Modules

| File | Responsibility |
|---|---|
| `gerador_proxy.py` | CLI, orchestration, validation loop |
| `fontes_proxy.py` | source parsing and endpoint normalization |
| `sites_proxy.py` | BR/global list scrapers |
| `validacao_proxy.py` | HTTPS validation, latency measurement, confirmations |
| `estado_proxy.py` | persistent state and attempt history |
| `relatorio_proxy.py` | report and export generation |
| `infra_proxy.py` | own-infrastructure manifests |
| `usar_proxies.py` | helper to consume the generated list |
| `test_*.py` | unit tests (`python -m unittest`) |

## Tests

```bash
python -m unittest discover -v
```

## Notes

- Free proxies are unreliable by nature: expect a low approval rate and rotate often.
- Respect the terms of the sites you access. The tool is for testing your own
  infrastructure, scraping public data within the rules, and geo-testing.
- Never route credentials through a free proxy.

## Community

<div align="center">

**Code Nexus** — server for source lists, validation rates, proxy pools and scraping
post-mortems.

<a href="https://discord.gg/codenexus">
  <img src="https://img.shields.io/discord/1549812486180438108?label=discord&logo=discord&logoColor=white&color=5865F2&style=for-the-badge" alt="Code Nexus on Discord">
</a>

<br>
<br>

<a href="https://discord.gg/codenexus">
  <img src="https://img.shields.io/badge/entrar%20no%20servidor-codenexus-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Join codenexus">
</a>

<br>
<br>

<a href="https://discord.gg/codenexus"><b>discord.gg/codenexus</b></a>

</div>

## License

MIT — see [`LICENSE`](LICENSE).
