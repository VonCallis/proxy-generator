# ARES Proxy

Test **HTTP, SOCKS4, and SOCKS5** proxies with real HTTPS requests. Track latency and exit IPs on the Windows dashboard, or run the same checks from the command line and export the results for your scripts.

**[Download for Windows x64](https://github.com/VonCallis/proxy-generator/releases/latest/download/ARES-Proxy.exe)** · [Release notes and SHA-256](https://github.com/VonCallis/proxy-generator/releases/latest) · [Command-line quick start](#command-line-quick-start) · [Reports and privacy](#reports-and-privacy)

![ARES Proxy showing seven of ten approved SOCKS5 proxies, their latency and exit IPs, and the live validation log](assets/ares-painel.png)

*The dashboard shows sample addresses and simulated response times. The desktop interface and command-line prompts are in Brazilian Portuguese.*

## Windows desktop

Download `ARES-Proxy.exe` and open it from a folder where you can save files. The executable includes Python and the validation engine.

1. Choose a protocol under **Protocolo**. Use **Países** to select worldwide or Brazilian website sources.
2. Set **Latência máxima** to the longest response time you will accept, in milliseconds. Set **Meta de aprovados** to the number of proxies you want to save.
3. Optionally, enter a URL under **Alvo** and a phrase under **Texto obrigatório na resposta** to check that the page returns the content you expect.
4. Click **Iniciar** or press **Enter**. The counter tracks approved proxies. The table shows each proxy’s address, latency, and exit IP.
5. Press **Esc** or click **Parar** to stop early. Use **Abrir pasta de saída** to find the files saved so far.

The desktop app combines websites, public feeds, and APIs. Turn off **Permitir saída repetida** if you want each approved proxy to have a different exit IP. The CLI requires unique exit IPs by default.

<details>
<summary>View the setup screen and default settings</summary>

![ARES Proxy setup screen showing the protocol selector, latency limit, approval goal, connection count, and optional target checks](assets/ares-inicio.png)

</details>

## Command-line quick start

The CLI requires Python 3.10 or later and uses only the standard library. Clone the repository, then run the examples from its root directory.

```sh
git clone https://github.com/VonCallis/proxy-generator.git
cd proxy-generator
python gerador_proxy.py --help
```

### Test your own list

Create `candidates.txt` with one endpoint per line, such as `host:port` or `http://host:port`. Use endpoints you have permission to test. Hostnames must resolve to public IPv4 addresses.

```sh
python gerador_proxy.py --modo arquivos --entrada candidates.txt --protocolo http --latencia 3000 --quantidade 10 --uma-rodada --saida proxies_demo.txt
```

This runs one round and saves up to ten proxies that meet the three-second latency limit. File mode skips public source collection. It still needs internet access to check the direct connection and each proxy.

Open `proxies_demo.csv` to compare results. If at least one proxy passed, try the exported URL list with the included client:

```sh
python usar_proxies.py --lista proxies_demo.urls.txt --url https://example.com/
```

Choose a new output name for the next run, or omit `--saida` to get a timestamped filename. ARES Proxy refuses to overwrite an existing report.

### Check a page through each proxy

This example uses website sources and checks for the words **Example Domain** in the response. Replace the URL and phrase with a page you are authorized to test.

```sh
python gerador_proxy.py --protocolo socks5 --latencia 3000 --quantidade 5 --alvo https://example.com/ --contem "Example Domain" --uma-rodada
```

Without `--uma-rodada`, the CLI keeps trying until it reaches the goal or you press **Ctrl+C**. It keeps results already saved. Run `python gerador_proxy.py` without arguments for interactive prompts. On Windows, `iniciar.bat` accepts the same options.

## How a proxy qualifies

1. **Establish a baseline.** ARES checks your direct connection with two IP identification services. If either check fails, the run stops before testing candidates.
2. **Verify the exit IP.** Each proxy must return an IP different from your direct connection. The exit IP must stay the same across at least two confirmations.
3. **Measure latency.** Each confirmation must meet the time limit. The measurement includes connection setup, proxy negotiation, TLS, and the HTTP response for an HTTPS check. The dashboard shows the slowest successful confirmation.
4. **Check the optional target.** With `--alvo`, the target must return HTTP 2xx. A response marked `cf-mitigated: challenge` fails. With `--contem`, the response must also contain the specified text. When a target is set, its request supplies the reported latency.

An approval describes the proxy at the time of the test. Public proxies can change or disappear. Avoid sending passwords, session cookies, or other private data through an untrusted proxy.

## Reports and privacy

With `--saida proxies_demo.txt`, the program creates five files in the same directory.

| File | What it contains |
| --- | --- |
| `proxies_demo.txt` | One approved endpoint per line, including credentials if supplied |
| `proxies_demo.urls.txt` | URLs for scripts using `http://`, `socks4://`, or `socks5h://` |
| `proxies_demo.csv` | Ranked results with latency, median, jitter, exit IP, confirmation count, and sources |
| `proxies_demo.json` | Run settings, totals, rejection reasons, source statistics, and approved proxies |
| `proxies_demo.diagnostico.jsonl` | One event per tested candidate, including failures |

**Direct IP privacy since v1.1.1.** ARES compares direct IPs in memory and excludes them from the candidate list. The JSON report omits `direct_ips`. If a proxy returns your direct IP, the diagnostic log records `mesma_saida` without writing that address. Approved proxies’ exit IPs remain visible.

Older reports are unchanged. Review files before sharing them. Proxy URLs can include credentials, and reports can include your target URL and search text.

## CLI reference

### Sources

Select a mode with `--modo`. The CLI defaults to `sites`. The desktop app uses `completo`.

| Mode | Candidate sources |
| --- | --- |
| `sites` | Brazilian and global proxy websites |
| `listas` | Public feeds, protocol-specific lists, and extra `--fonte` URLs |
| `apis` | Configured APIs or the built-in ProxyScrape and Geonode feeds, plus `--api-url` |
| `arquivos` | Files passed with `--entrada`, falling back to `candidatos.txt` if present |
| `dns` | Configured hostnames and `--host` endpoints resolved to public IPv4 addresses |
| `infra` | Your own endpoint manifests supplied through `--infra-manifest` or the configuration file |
| `historico` | Previous approvals from the history file, subject to the saved-state filter |
| `completo` | Websites, lists, and APIs |
| `misto` | All sources above except approval history |

**Country selection applies to websites.** `--paises todos` includes worldwide sources. `--paises br` limits the websites to Brazilian sources. It does not filter global feeds or APIs, or verify the geographic location of an exit IP.

Repeat `--entrada`, `--fonte`, `--api-url`, `--host`, or `--infra-manifest` to supply multiple sources. Feed and API URLs can include `{protocol}`, which expands to the selected protocol.

### Validation and output

| Option | CLI default | Meaning |
| --- | --- | --- |
| `--protocolo` | Prompt | Choose `http`, `socks4`, or `socks5` |
| `--latencia` | Prompt, 170 ms suggested | Maximum request time in milliseconds |
| `--quantidade` | Prompt, 10 suggested | Number of approved endpoints to save |
| `--conexoes` | `40` | Concurrent tests, up to 200 |
| `--confirmacoes` | `2` | Successful confirmations per proxy, minimum 2 |
| `--busca` | `ampla` | Include candidates with uncertain protocol labels, or use `normal` for labeled entries |
| `--alvo` | Off | HTTP or HTTPS target URL without embedded credentials |
| `--contem` | Off | Required text in the target response. Requires `--alvo` |
| `--max-corpo` | `2097152` | Maximum target response size in bytes (2 MiB) |
| `--permitir-saida-repetida` | Off | Allow multiple endpoints to share an exit IP |
| `--atualizar-minutos` | `5` | Source refresh interval during a run |
| `--uma-rodada` | Off | Stop after one round even if the goal was missed |
| `--saida` | Timestamped TXT file | Output path and base name for companion reports |

**Exit codes** — `0` means the goal was reached. `1` indicates a runtime error. `2` means the run stopped short of the goal or the arguments were invalid.

### State and retries

ARES remembers approved endpoints across runs. If a list that worked yesterday produces no new results, check the history and SQLite state before increasing the latency limit.

| Option | Behavior |
| --- | --- |
| `--estado` | Stores source snapshots and attempts in SQLite. Defaults to `D:\ProxyGerador\estado.sqlite3` when drive D exists, otherwise `estado_proxy.sqlite3` |
| `--historico` | Sets the approval history file. Defaults to `historico_proxies.json` |
| `--sem-historico` | Disables JSON history reads and writes. SQLite state still applies |
| `--retentar-falhas-horas` | Waits six hours by default before retrying temporary failures. The delay doubles after each failure, up to 48 hours with the default setting |
| `--retestar-horas` | Compatibility override for the retry interval. Set to `0` to disable retries |

To retest an existing list without deleting your history, use `--modo arquivos` with the list as `--entrada`, a **new** `--estado` path, and `--sem-historico`. The `historico` mode alone can yield no candidates because saved approvals are filtered out.

### Configure your own sources

Use [fontes.exemplo.json](fontes.exemplo.json) as a template. Remove or replace the placeholder URLs and hostnames before use. ARES loads `fontes.json` from the working directory when present, or you can specify a file with `--config`.

| Key | Meaning |
| --- | --- |
| `apis` | Replaces the default API list when present. Use `--api-url` to append a source instead |
| `apis[].url` | Required endpoint URL, optionally containing `{protocol}` |
| `apis[].name` | Display name for diagnostics |
| `apis[].format` | `text` (default), `json`, or `auto` |
| `apis[].data_field` | Dot-separated path to a list in a JSON response, such as `data.items` |
| `apis[].headers` | Fixed HTTP request headers |
| `apis[].headers_env` | Maps header names to environment variable names. Missing variables cause the source to be skipped |
| `hosts` | Hostname endpoints such as `socks5://proxy.example.com:1080` |
| `infra_manifests` | Paths to `endpoints.json` files relative to the configuration file |

JSON feeds can return endpoint strings or objects with an address (`ip`, `host`, or `address`), `port`, and optional protocol and credential fields. SOCKS4 uses only the username.

For a server you manage, [infra_proxy.py](infra_proxy.py) generates a 3proxy configuration, a Docker Compose file, and an endpoint manifest. Replace the example addresses with your server and permitted client network. Review the generated files before deploying them.

```sh
python infra_proxy.py --host 203.0.113.10 --cliente 198.51.100.0/24 --saida infra_gerada
python gerador_proxy.py --modo infra --infra-manifest infra_gerada/endpoints.json --protocolo http --latencia 3000 --quantidade 1 --uma-rodada
```

## Development

To run the desktop app from source, install CustomTkinter in your Python environment:

```sh
python -m pip install -r requirements.txt
python ares_proxy.py
```

Run the offline smoke tests or the full suite from the repository root:

```sh
python -m unittest test_smoke -v
python -m unittest discover -v
```

On Windows, [build_exe.bat](build_exe.bat) packages the app as `dist\ARES Proxy.exe`. The [release workflow](.github/workflows/windows.yml) tests tagged builds, checks the packaged engine, and publishes `ARES-Proxy.exe` with its SHA-256 checksum.

<details>
<summary>Source map</summary>

| Module | Responsibility |
| --- | --- |
| [ares_proxy.py](ares_proxy.py) | Desktop interface and embedded engine entry point |
| [gerador_proxy.py](gerador_proxy.py) | CLI, candidate collection, and validation rounds |
| [fontes_proxy.py](fontes_proxy.py) | Endpoint parsing, feeds, DNS, configuration, and approval history |
| [sites_proxy.py](sites_proxy.py) | Website adapters |
| [validacao_proxy.py](validacao_proxy.py) | Network transport, exit IP checks, and target validation |
| [estado_proxy.py](estado_proxy.py) | SQLite state and retry scheduling |
| [relatorio_proxy.py](relatorio_proxy.py) | Reports, exports, and diagnostics |
| [infra_proxy.py](infra_proxy.py) | Configuration for self-hosted proxies |
| [usar_proxies.py](usar_proxies.py) | HTTP client for exported proxy lists |

</details>

## Community and license

[Code Nexus on Discord](https://discord.gg/codenexus) · [Original project by hisigma](https://github.com/hisigma/proxy-generator)

Released under the [MIT License](LICENSE). Copyright © 2026 hisigma.
