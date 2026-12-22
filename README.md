# ARES Proxy

Configure a coleta e acompanhe a validação de proxies HTTP, SOCKS4 e SOCKS5 em uma única janela. O painel mostra o progresso da busca, a latência e o IP de saída de cada proxy aprovado.

![Painel do ARES Proxy com sete de dez proxies aprovados, tabela de latências e log de validação](assets/ares-painel.png)

*Demonstração da interface com endereços e tempos de resposta fictícios.*

Builds a working proxy pool for you: scrapes Brazilian and global free-proxy
sources, deduplicates, then validates every candidate with real HTTPS requests —
latency measured end to end, multiple confirmations required, optional target-URL and
response-text checks — and exports only what survives, as `ip:port` lines for your
scraper or as CSV/JSON with latency and status.

---

**Resumo em português:** o programa monta um pool de proxies funcionais. Ele coleta
candidatos em feeds públicos (brasileiros e globais), em APIs TXT/JSON, em arquivos
locais, em nomes de host resolvidos por DNS e em
manifestos da sua própria infraestrutura; remove duplicados e testa **cada** candidato
com requisições HTTPS reais. Só é salvo o que passa em todas as confirmações: latência
medida de ponta a ponta na requisição HTTPS completa, IP de saída diferente da conexão
direta e estável entre as confirmações, além das checagens opcionais de URL de destino e
texto na resposta.

Protocolos: **HTTP, SOCKS4 e SOCKS5** (com usuário/senha quando a fonte informa
credenciais). Os proxies aprovados ficam num histórico e numa base de estado SQLite:
aprovados não são retestados e falhas temporárias voltam depois de uma espera
progressiva, então execuções repetidas melhoram em vez de recomeçar do zero.

**CLI:** só biblioteca padrão do Python. **Interface desktop:** CustomTkinter no Windows.

<p>
<img alt="python" src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white">
<img alt="deps" src="https://img.shields.io/badge/CLI%20dependencies-none-brightgreen">
<img alt="license" src="https://img.shields.io/badge/license-MIT-blue">
<img alt="platform" src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey">
</p>


## Aplicativo desktop ARES Proxy

![Tela inicial do ARES Proxy com seleção de protocolo, país, limite de latência e meta de aprovados](assets/ares-inicio.png)

A interface do Windows permite escolher HTTP, SOCKS4 ou SOCKS5, definir o limite de
latência, a quantidade, as conexões simultâneas e as confirmações por proxy, e acompanhar
o progresso da validação (aprovados, log e contador). O modo **Completo** combina sites,
listas públicas e APIs. Também dá para abrir a pasta de saída direto pela interface.

Com Python 3.10 ou superior instalado:

    python -m pip install -r requirements.txt
    python ares_proxy.py

Para empacotar o aplicativo no Windows, execute **build_exe.bat**. Ele grava
**dist\ARES Proxy.exe** (executável único, com o motor embutido). Veja
[o guia da interface](LEIA-ME-INTERFACE.txt) para os detalhes de configuração.


## Por que não usar só uma lista pronta

Listas públicas de proxies estão quase todas mortas. Baixar uma lista dá milhares de
endereços e quase nenhum responde. Esta ferramenta inverte o fluxo: ela **testa primeiro**
e só o que sobrevive vai para o arquivo de saída.

- um proxy precisa passar em **N confirmações** (padrão 2, mínimo 2) antes de ser salvo
- a latência é medida em uma **requisição HTTPS completa**, não em um handshake TCP
- o IP de saída precisa ser **diferente do IP da conexão direta** e **igual entre as
  confirmações** (saída que muda é descartada)
- opcionalmente o proxy precisa acessar uma **URL de destino** e devolver o **texto
  exigido**
- aprovados ficam registrados, então você não retesta o que já funciona
- falhas temporárias são retestadas depois de uma espera progressiva, em vez de
  descartadas para sempre


## Recursos

- **Várias origens**: feeds públicos templados (`{protocol}`) e feeds por protocolo,
  sites brasileiros e globais, APIs TXT/JSON, arquivos locais,
  hosts resolvidos por DNS, manifestos da sua própria infraestrutura e o
  histórico de aprovados
- **Protocolos**: HTTP, SOCKS4 e SOCKS5, com credenciais embutidas quando a fonte as
  fornece (`usuario:senha@ip:porta`); SOCKS4 usa apenas usuário
- **Busca ampla**: `--busca ampla` (padrão) também aproveita endpoints publicados com o
  protocolo "a confirmar", que passam pelo mesmo validador real
- **Concorrência**: 40 testes simultâneos por padrão, configurável até 200
- **Estado persistente**: `--estado` guarda o banco SQLite (snapshots das fontes com TTL
  e histórico de tentativas). Aprovados ficam **bloqueados**; falhas temporárias voltam
  após `--retentar-falhas-horas` (padrão 6h), com a espera dobrando a cada nova falha até
  8x
- **Histórico**: `--historico` mantém os aprovados entre execuções; `--modo historico`
  reutiliza essa lista como candidatos e `--sem-historico` desliga leitura/gravação
- **Validação de destino**: `--alvo URL` exige resposta 2xx (desafio do Cloudflare, sinalizado
  por `cf-mitigated: challenge`, é reprovado) e `--contem texto` exige o texto na resposta;
  `--max-corpo` limita o tamanho lido
- **Atualização ao vivo**: com o programa aberto, as fontes são renovadas a cada
  `--atualizar-minutos` minutos (padrão 5)
- **Exportação**: TXT com um proxy por linha, relatório JSON/CSV com latência, jitter,
  IP de saída e origens, `.urls.txt` com URLs prontas para scripts e `.diagnostico.jsonl`
  com um evento JSON por candidato testado
- **Sem repetição de saída**: por padrão dois endpoints diferentes com o mesmo IP de
  saída não são salvos juntos; use `--permitir-saida-repetida` para aceitar ambos


## Instalação

Requer **Python 3.10 ou superior**. Fora o Python, nada:

```bash
python gerador_proxy.py
```

O CLI não tem dependências externas. Só a interface gráfica precisa do CustomTkinter:

```bash
python -m pip install -r requirements.txt
python ares_proxy.py
```

No Windows, `iniciar.bat` faz o mesmo que `python gerador_proxy.py`, procurando sozinho o
Python (`py -3`, `python` ou `python3`) e aceitando as mesmas opções:
`iniciar.bat --protocolo http --quantidade 50`.


## Início rápido

Observação: sem `--protocolo`, `--latencia` e `--quantidade` o programa pergunta esses
valores no console. Sem `--uma-rodada`, ele continua abrindo rodadas até atingir a meta ou
até você interromper com Ctrl+C (os aprovados já salvos são preservados).

Coletar proxies HTTP brasileiros que respondam em menos de um segundo:

```bash
python gerador_proxy.py --protocolo http --paises br --latencia 1000 --quantidade 50
```

Aceitar só proxies que carregam uma página específica e contêm um marcador:

```bash
python gerador_proxy.py --protocolo socks5 \
  --alvo "https://example.com/check" --contem "OK" --quantidade 20
```

Testar uma lista que você já tem, sem raspar nada da internet:

```bash
python gerador_proxy.py --modo arquivos --entrada minha-lista.txt \
  --latencia 3000 --quantidade 100 --uma-rodada
```

Usar uma configuração própria de fontes (o programa usa `fontes.json` automaticamente se
existir na pasta):

```bash
copy fontes.exemplo.json fontes.json
python gerador_proxy.py --modo apis --protocolo http --latencia 3000 --quantidade 30
```

Consumir a lista aprovada em uma requisição real:

```bash
python usar_proxies.py --lista proxies_http_20240101_120000_000001.urls.txt \
  --url https://example.com/
```

Gerar a configuração de um servidor próprio (3proxy + Docker) e depois usá-lo como fonte
(troque os IPs do exemplo pelos seus):

```bash
python infra_proxy.py --host 203.0.113.10 --cliente 198.51.100.0/24 --saida infra_gerada
python gerador_proxy.py --modo infra --infra-manifest infra_gerada/endpoints.json --uma-rodada
```


## Opções principais

| Opção | Padrão | O que faz |
|---|---|---|
| `--protocolo` | pergunta no console | `http`, `socks4` ou `socks5` |
| `--latencia` | pergunta no console (sugere 170) | latência máxima da requisição HTTPS completa, em ms |
| `--quantidade` | pergunta no console (sugere 10) | quantidade exata de proxies únicos a salvar |
| `--modo` | `sites` | origem dos candidatos: `sites`, `completo`, `misto`, `listas`, `arquivos`, `apis`, `dns`, `historico`, `infra` |
| `--paises` | `todos` | `todos` = sites BR + sites globais; `br` = só os sites brasileiros (listas e APIs globais continuam entrando) |
| `--conexoes` | `40` | testes simultâneos (máximo 200) |
| `--confirmacoes` | `2` | aprovações por proxy antes de salvar; mínimo 2 (a saída é verificada em dois serviços) |
| `--alvo` | — | URL que o proxy precisa acessar, além da verificação de saída (HTTP/HTTPS, sem credenciais) |
| `--contem` | — | texto obrigatório na resposta do alvo; exige `--alvo` |
| `--max-corpo` | `2097152` | tamanho máximo lido da resposta do alvo, em bytes (2 MiB) |
| `--busca` | `ampla` | `ampla` também confirma protocolos em endpoints publicados alternativos; `normal` usa só o que está rotulado |
| `--saida` | `proxies_<protocolo>_<AAAAMMDD_HHMMSS>_<micros>.txt` | arquivo TXT de saída (recusa sobrescrever arquivo existente) |
| `--entrada` | `candidatos.txt` se existir | arquivo de candidatos; pode repetir |
| `--fonte` | — | URL extra de lista TXT; aceita `{protocol}`; pode repetir |
| `--api-url` | — | API extra TXT/JSON (formato detectado); aceita `{protocol}`; pode repetir |
| `--config` | `fontes.json` se existir | JSON de configuração das fontes (veja `fontes.exemplo.json`) |
| `--host` | — | endpoint por hostname, ex. `socks5://servidor:1080`; pode repetir (resolvido por DNS, só IPv4 público) |
| `--infra-manifest` | — | `endpoints.json` da sua infraestrutura; pode repetir |
| `--historico` | `historico_proxies.json` | histórico de aprovados entre execuções |
| `--sem-historico` | desligado | não lê nem grava o histórico |
| `--estado` | `D:\ProxyGerador\estado.sqlite3` se a unidade `D:` existir, senão `estado_proxy.sqlite3` | banco de fontes e de tentativas |
| `--retentar-falhas-horas` | `6` | espera inicial para retestar falhas temporárias (dobra a cada nova falha) |
| `--retestar-horas` | — | compatibilidade: ajusta a mesma espera; `0` desativa o reteste (aprovados continuam bloqueados) |
| `--atualizar-minutos` | `5` | intervalo de renovação das fontes enquanto o programa fica aberto |
| `--permitir-saida-repetida` | desligado | aceita endpoints diferentes com o mesmo IP de saída |
| `--uma-rodada` | desligado | encerra após testar os candidatos atuais, mesmo abaixo da meta |

Lista completa: `python gerador_proxy.py --help`.

### Modos de coleta

| Modo | Origens usadas |
|---|---|
| `sites` | sites raspados (BR e, conforme `--paises`, globais) |
| `listas` | feeds públicos templados + feeds por protocolo + `--fonte` |
| `apis` | `apis` do JSON de configuração (ou as duas APIs padrão: ProxyScrape e Geonode) + `--api-url` |
| `arquivos` | `--entrada` (ou `candidatos.txt`) |
| `dns` | `hosts` do JSON + `--host`, resolvidos por DNS para IPv4 público |
| `infra` | `infra_manifests` do JSON + `--infra-manifest`, gerados por `infra_proxy.py` |
| `historico` | só os aprovados do histórico |
| `misto` | todas as origens acima combinadas, exceto o histórico |
| `completo` | sites + listas + APIs (volume máximo, sem arquivos locais) |

### Arquivo de configuração (`fontes.exemplo.json`)

Copie `fontes.exemplo.json` para `fontes.json` e ajuste. JSON não tem comentários, então
os exemplos "troque a URL" estão apenas como demonstração de formato.

| Campo | O que faz |
|---|---|
| `apis` | lista de APIs; **se presente, substitui as APIs padrão**, então inclua ProxyScrape/Geonode se quiser mantê-las |
| `apis[].url` | obrigatória; aceita `{protocol}` |
| `apis[].name` | nome exibido nas mensagens de erro |
| `apis[].format` | `text` (padrão), `json` ou `auto` |
| `apis[].data_field` | caminho dentro do JSON, separado por pontos (ex.: `data` ou `resultado.itens`) |
| `apis[].headers` | cabeçalhos fixos enviados na requisição |
| `apis[].headers_env` | mapa `cabeçalho → nome da variável de ambiente` (a variável precisa estar definida, senão a API é ignorada) |
| `hosts` | endpoints por hostname, ex. `socks5://servidor:1080` |
| `infra_manifests` | caminhos (relativos à pasta do JSON) de `endpoints.json` |

Respostas JSON podem ser uma lista de strings `ip:porta` ou de objetos com `ip`/`host`/
`address`, `port`, `protocols`/`protocol`, `username` e `password`.


## Saída

**Privacidade a partir da versão 1.1.1** — O validador compara em memória o IP da
conexão direta com a saída de cada proxy. O JSON não inclui mais `direct_ips`.
Quando as saídas coincidem, o diagnóstico registra `mesma_saida` sem gravar o IP
observado. Se uma lista incluir o próprio IP da conexão como candidato, ele
é descartado antes dos testes. Os IPs de saída dos proxies aprovados continuam disponíveis.

A atualização não altera relatórios antigos. Revise os arquivos antes de
compartilhá-los, especialmente se usou URLs privadas ou proxies com credenciais.

Com `--saida base.txt` (ou o nome padrão `proxies_<protocolo>_<data>_<micros>.txt`):

| Arquivo | Conteúdo |
|---|---|
| `base.txt` | um proxy por linha, `ip:porta` (ou `usuario:senha@ip:porta` quando a fonte traz credenciais) |
| `base.json` | relatório estruturado: contexto da execução, testados, salvos, motivos de reprovação, estatísticas por origem e a lista de aprovados (latência, mediana, jitter, IP de saída, origens) |
| `base.csv` | os aprovados em CSV (UTF-8 com BOM): `proxy_url`, `exit_ip`, `latency_ms`, `median_ms`, `jitter_ms`, `confirmations`, `target_status`, `sources`, `checked_at` |
| `base.urls.txt` | URLs prontas para scripts, uma por linha (`socks5h://` para SOCKS5, `http://` ou `socks4://` nos demais) |
| `base.diagnostico.jsonl` | um evento JSON por candidato testado, com resultado, motivo e origens (sempre gerado, serve para auditar a rodada) |

Todos os arquivos são criados em modo exclusivo: se já existirem, o programa aborta em vez
de sobrescrever. Interromper com Ctrl+C mantém o que já foi salvo.

Códigos de saída: `0` meta atingida, `2` encerrou abaixo da meta (ou erro de argumento),
`1` erro de execução (rede, configuração, disco).


## Módulos

| Arquivo | Responsabilidade |
|---|---|
| `gerador_proxy.py` | CLI, orquestração, coleta, laço de validação e gravação |
| `fontes_proxy.py` | parsing de fontes, endpoints, APIs, DNS, histórico e config JSON |
| `sites_proxy.py` | raspagem dos sites brasileiros e globais |
| `validacao_proxy.py` | requisição real pelo proxy, IP de saída, latência e confirmações |
| `estado_proxy.py` | estado SQLite: snapshots das fontes e histórico de tentativas |
| `relatorio_proxy.py` | geração dos relatórios JSON/CSV, `.urls.txt` e `.diagnostico.jsonl` |
| `infra_proxy.py` | gera 3proxy + Docker + `endpoints.json` da sua infraestrutura |
| `ares_proxy.py` | interface desktop (CustomTkinter) e modo `--engine` |
| `usar_proxies.py` | consome a lista aprovada para acessar uma URL |
| `test_*.py` | testes (`python -m unittest`) |


## Testes

```bash
python -m unittest discover -v
```

Testes rápidos e sem rede (inclui o smoke test da CLI, da interface em `--engine --help`
e da configuração de exemplo):

```bash
python -m unittest test_smoke -v
```


## Observações

- Proxies gratuitos são instáveis por natureza: espere uma taxa de aprovação baixa e
  rotacione com frequência.
- Respeite os termos dos sites que você acessa. A ferramenta serve para testar sua própria
  infraestrutura, coletar dados públicos dentro das regras e testar geolocalização.
- Nunca trafegue credenciais por um proxy gratuito.
- Rode os comandos da pasta do projeto: `fontes.json`, `candidatos.txt` e o estado padrão
  são procurados no diretório atual.
- Para começar do zero, aponte `--estado` e `--historico` para arquivos novos (ou apague
  o `.sqlite3`); os aprovados ficam bloqueados permanentemente no banco.
- A conexão direta é verificada em dois serviços antes de qualquer teste; se ela falhar, o
  programa para sem testar candidatos.


## Comunidade

<div align="center">

**Code Nexus** — servidor com listas de fontes, taxas de validação, pools de proxy e
análises de scraping.

<a href="https://discord.gg/codenexus">
  <img src="https://img.shields.io/discord/1549812486180438108?label=discord&logo=discord&logoColor=white&color=5865F2&style=for-the-badge" alt="Code Nexus no Discord">
</a>

<br>
<br>

<a href="https://discord.gg/codenexus">
  <img src="https://img.shields.io/badge/entrar%20no%20servidor-codenexus-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Entrar no codenexus">
</a>

<br>
<br>

<a href="https://discord.gg/codenexus"><b>discord.gg/codenexus</b></a>

</div>

## Licença

MIT — veja [`LICENSE`](LICENSE). Copyright (c) 2026 hisigma
([repositório original](https://github.com/hisigma/proxy-generator)).
