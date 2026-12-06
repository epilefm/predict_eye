# Predict Eye

Aplicativo desktop (Windows, Python + PySide6) para os módulos **WOONYOUNG WYES IoT SSR**
(master + até 40 slaves). Substitui o par "gathering + app" do sistema antigo por um sistema
único, com:

- **Monitoramento ao vivo** de cada master e de cada equipamento: ligado/desligado, sem
  comunicação, potência, corrente, tensão, **temperatura** e fator de potência. No topo, os
  indicadores do que importa ver de longe: potência agora, consumo de hoje (kWh e R$), quantos estão
  ligados, o que precisa de atenção e a **próxima ação automática** (o próximo ligar/desligar
  programado). Cada cartão tem uma faixa colorida de estado (verde ligado, cinza desligado, vermelho
  sem comunicação ou alarme, amarelo leitura que não confere). Filtro por várias
  linhas ao mesmo tempo, por situação (ligados, desligados, com problema) e busca por nome, código ou
  IP. Duas visualizações: **cartões** ou **lista** compacta e ordenável (com o IP do master).
- **Aviso imediato** quando um master ou equipamento para de responder ou entra em alarme
  (temperatura/corrente), na tela e na bandeja do Windows.
- **Ligar/desligar** individual, por linha inteira (um equipamento por vez, com intervalo, para
  evitar pico de partida) ou por agendamento. Toda ação fica registrada com quem fez.
- **Agendador**, como o Agendador de Tarefas do Windows: dias da semana, todo dia, dias do mês,
  uma vez; "desligar e religar após X horas"; validade; pausa geral; prévia da semana e alerta de
  conflitos.
- **Consumo e temperatura por período**: minuto, hora, dia, semana, mês e ano, por equipamento,
  por linha ou total, com custo estimado (tarifa) e exportação CSV. A aba **Resumo** mostra o consumo
  do período comparado com o mesmo trecho do período anterior, o custo, a maior potência e a maior
  temperatura (com equipamento e horário), o consumo por linha e os maiores consumidores.
- **Cadastro didático** de linhas, masters (IP, porta, protocolo) e equipamentos (número do slave),
  com "Testar conexão", "Descobrir porta" e "Detectar slaves".
- **Diagnóstico**: o que você faria no ezTCP Manager e mais (ping, portas, protocolo, procurar
  slaves, ler registradores crus, testar o relé), com explicação em cada passo.
- Gravação no **SQL Server** já existente no PC servidor, em tabelas próprias (`pe_*`), sem tocar
  nas tabelas do sistema antigo.

## Instalação nos PCs da fábrica (sem internet)

1. Baixe o **`PredictEye-Setup-1.9.0.exe`** na página
   [Releases](https://github.com/epilefm/predict_eye/releases/latest) do GitHub, num PC com internet
   (ou gere com `gerar_instalador.bat`: ele fica na pasta `dist`), e copie para um pendrive. É um
   arquivo só, com ~25 MB.
2. No PC, dê dois cliques nele e siga as telas. Por padrão instala para todos os usuários (o Windows
   pede permissão de administrador). Quem não é administrador pode escolher *Instalar só para mim*.
3. Pronto: o ícone do Predict Eye aparece na Área de Trabalho e no Menu Iniciar (*Predict Eye* e
   *Predict Eye (demonstração)*).

- **Requisitos:** Windows 10 ou 11, 64 bits. Nada mais precisa ser instalado: Python, Qt e o runtime
  do Visual C++ já vão dentro. Para o SQL Server, o driver "SQL Server" que vem com o Windows
  funciona; o *ODBC Driver 18 for SQL Server* da Microsoft é recomendado.
- **Aviso "O Windows protegeu o computador":** o instalador não tem assinatura digital. Se ele chegar
  por download ou e-mail, o SmartScreen pode avisar: clique em *Mais informações* e depois em
  *Executar assim mesmo*. Copiado por pendrive, normalmente o aviso não aparece. Antivírus
  corporativo pode pedir liberação.
- **Atualizar:** rode o instalador novo por cima. Ele fecha o app e o serviço, troca os arquivos e
  religa o serviço. A configuração e os dados são mantidos.
- **Desinstalar:** Configurações do Windows → Aplicativos → Predict Eye. A configuração, os logs e o
  banco de teste ficam em `C:\ProgramData\PredictEye` (o SQL Server não é tocado).
- **Instalação silenciosa (TI):** `PredictEye-Setup-1.9.0.exe /VERYSILENT /TASKS="desktopicon"`.
- **Versão portátil:** `PredictEye-1.9.0-portatil.zip`. Descompacte em qualquer pasta (ou pendrive) e
  abra o `PredictEye.exe`. Tudo fica dentro da pasta `dados`, ao lado do programa.
- **Se algo der errado:** *Configurações → Verificar instalação*, ou `PredictEye.exe --verificar`, que
  grava `logs\verificacao.txt` com o que está faltando.

Na primeira abertura, o app pergunta onde guardar os dados (SQL Server ou arquivo local de teste).

## Primeiros passos

**Mais rápido:** *Cadastro → Masters → Procurar na rede*. O app varre a rede deste PC (ex.:
192.168.20.1–254) e acha os módulos: IP, porta, protocolo (TCP ou RTU sobre TCP) e quais slaves
respondem. Marque os que quer e ele cadastra as linhas, os masters e os equipamentos de uma vez, sem
precisar do ezTCP Manager. No nome, `{final}` vira o último número do IP (`SMD-{final}` → SMD-214). Os
masters já cadastrados não são tocados. Se faltar algum módulo, o sistema antigo pode estar conectado
nele (o módulo aceita uma conexão por vez).

Passo a passo manual:

1. **Configurações → Banco de dados**: use *Localizar no PC/rede* para achar o SQL Server e
   *Criar banco* para criar um banco próprio (ex.: `PredictEye`).
2. **Cadastro → Linhas**: uma linha para cada linha física.
3. **Cadastro → Módulos master**: IP do visor do master, porta (normalmente 502), *Testar conexão*.
4. **Detectar slaves**: o app pergunta a cada número de 1 a 40 e cadastra os que responderem.
5. **Diagnóstico → Ler registradores**: confirme o mapa de registradores (veja abaixo) e marque
   o perfil como *conferido*.

## Ligado ou desligado: como o app decide

Ligar e desligar é a função principal. O estado mostrado combina duas leituras do módulo:

| Leitura do relé | Consumo (corrente/potência) | O app mostra |
|---|---|---|
| ligado | sim | **Ligado** |
| ligado | não | **Ligado · sem consumo** (energizado, mas a máquina está parada) |
| desligado | não | **Desligado** |
| desligado | **sim** | **Ligado · relé não confere** (amarelo), com um aviso em Eventos |
| sem leitura | sim / não | Ligado / Desligado pelo consumo |

"Relé não confere" quer dizer que o endereço do *estado do relé* no perfil está errado: não existe
consumo com o equipamento desligado. Rode *Diagnóstico → Descobrir mapa*, que acha o endereço certo.
O botão sempre segue o que está na tela: um equipamento mostrado como ligado tem o botão **Desligar**.

Consumo quer dizer corrente de pelo menos 0,15 A e potência de pelo menos 30 W. Abaixo disso é resíduo
de medição. Com as duas medidas, elas precisam concordar.

**Confirmação dos comandos:** depois de ligar ou desligar, o app lê o relé de volta. Se essa leitura
não confirmar, ele confere pelo consumo antes de dar o comando como falho ("Desligado — confirmado pelo
consumo"). Se nem o relé nem o consumo confirmarem, o comando aparece como **falha**, nunca como sucesso.

**Fazer o comando funcionar (teste guiado):** em *Diagnóstico → passo 5*, preencha a função, o endereço
e os valores do comando. Se o módulo tiver **trava de escrita** (write lock), marque "destravar a escrita"
com o endereço e o valor que destravam. Esses módulos respondem OK ao comando, mas ignoram tudo enquanto a
trava está fechada. O botão "Preencher" monta o modelo comum *destravar no endereço 0 (=1) + liga/desliga
no endereço 1 (1 liga, 0 desliga)*; confira com o manual do módulo. Ao enviar, o app guarda antes os
valores atuais desses endereços e pergunta se o equipamento obedeceu:
- **Não → Desfazer** devolve os valores originais (inclusive a trava);
- **Sim → Salvar no perfil**: o Monitoramento e os agendamentos passam a usar esse comando. Quando o
  comando é por registrador (função 06), o próprio registrador vira a leitura do estado do relé.

**Aprender com o sistema antigo (sem Wireshark nem Modbus Poll):** se o Predict Eye estiver no mesmo PC do
sistema antigo, em *Diagnóstico → passo 5 → "Aprender com o sistema antigo…"*:
1. clique em Começar (o Windows pede permissão de administrador, exigência dele para escutar a rede);
2. **desligue** um equipamento pelo sistema antigo e clique em "Já desliguei";
3. **ligue** o mesmo equipamento pelo sistema antigo e clique em "Já liguei".

O app só **escuta** (não envia nada) e compara o que o sistema antigo gravou nas duas vezes. O
resultado é o comando exato (trava de escrita, endereço, valor de ligar e de desligar), que é salvo no
perfil com um clique. Ele também mostra o que o sistema antigo lê de cada módulo (endereços e valores),
o que ajuda a montar o mapa das medidas. Durante o aprendizado, a coleta do Predict Eye fica pausada,
para o sistema antigo conseguir falar com os módulos. Tudo o que foi escutado fica em
`logs\escuta_*.jsonl`. Se aparecer um aviso do Firewall do Windows, clique em "Permitir".

**Um perfil por tipo de módulo:** a linha 13 (master + slaves) e as linhas de módulo único têm mapas
diferentes. Use *Cadastro → Perfis → "Usar em vários masters…"* para escolher, de uma vez, quais masters
usam cada perfil. O "Descobrir mapa" cria, por padrão, um perfil novo só para o master testado, com a
opção de marcar outros masters iguais.

**Uma medida que o módulo recusa não apaga as outras:** se um endereço do perfil não existir no módulo,
só aquela medida fica de fora (aviso no log e no painel do equipamento). Antes, ela derrubava todas as
leituras do ciclo, inclusive a temperatura.

**A coleta nunca liga nem desliga nada:** ela só lê. Os equipamentos só são acionados por um clique
(com quem fez registrado em Eventos), por um agendamento seu, ou pelo assistente "Descobrir mapa" quando
você escolhe "o app desliga", com confirmação antes.

## Modo demonstração

*Predict Eye (demonstração)* no Menu Iniciar (ou `PredictEye.exe --demo`) sobe dois masters
simulados (um Modbus TCP, um RTU sobre TCP), 20 equipamentos, 60 dias de histórico, um equipamento
sem comunicação e um em alarme. Usa um banco separado. Nenhum equipamento real é acionado.

## Iniciar com o Windows (coleta 24 horas)

O app coleta enquanto estiver aberto. Ao fechar a janela, ele continua rodando na bandeja, perto do
relógio. Em *Configurações → Iniciar com o Windows* há duas formas de a coleta não depender de
alguém abrir o app:

- **Abrir o Predict Eye ao entrar no Windows**: uma caixa de marcar. Não pede senha. Serve para PCs
  que entram no Windows sozinhos (login automático).
- **Coleta como serviço (PC servidor)**: botão *Ativar*. Pede o usuário e a senha do Windows (o mesmo
  usuário que acessa o SQL Server) e a permissão de administrador. Cria a tarefa "PredictEye Coleta",
  que começa 1 minuto depois que o PC liga, mesmo sem ninguém entrar no Windows, e roda sem janela.
  A tarefa é criada **sem o limite de 3 dias** que o Windows põe por padrão e roda também na bateria.
  Se o processo cair, ela reinicia a cada 1 minuto. Contas sem senha não funcionam aqui (o Windows
  bloqueia); nesse caso, use a primeira opção com login automático.

Com a coleta rodando como serviço, qualquer app aberto (nesse PC ou em outro) vira tela de
visualização e comando. Os comandos vão pela tabela `pe_command`.

**Só um coletor fala com os módulos por vez.** Isso é importante porque o ezTCP costuma aceitar uma
única conexão. A exclusividade é garantida pelo banco (`pe_engine`). Se o coletor cair, outro assume
em até 30 s.

## Arquitetura

```
 Módulos WYES ─(Modbus TCP ou RTU/TCP)─▶ Coletor (1 thread por master)
                                            │  amostras ao vivo
                                            ▼
                         Estado ao vivo + alarmes ──▶ Telas (local: direto; remoto: pe_live_status)
                                            │
                         Gravador em lote ──▶ SQL Server: pe_reading (janela) + pe_energy_hour (resumo)
                                            │            (fica em memória se o banco cair)
                         Agendador ─────────┘──▶ fila de comandos ──▶ worker do master ──▶ relé
```

| Pasta | Conteúdo |
|---|---|
| `predicteye/modbus` | Cliente Modbus próprio (TCP e RTU sobre TCP), decodificação, servidor para testes |
| `predicteye/device` | Perfil (mapa de registradores), leitura/comando, diagnóstico, simulador |
| `predicteye/engine` | Coletor, estado e alarmes, cálculo de energia, gravador, agendador |
| `predicteye/db` | Tabelas, repositório, relatórios por período, ferramentas do SQL Server |
| `predicteye/ui` | Interface PySide6 |
| `ferramentas` | `simulador.py`, `inspecionar_banco.py`, `gerar_instalador.py` |
| `packaging` | Receita do executável (PyInstaller) e do instalador (Inno Setup) |
| `tests` | 133 testes automáticos (rede, banco, motor, interface, design, serviço e instalação) |

## Banco de dados

Tabelas criadas automaticamente, todas com prefixo `pe_`:

| Tabela | Uso |
|---|---|
| `pe_line`, `pe_master`, `pe_equipment`, `pe_profile` | Cadastro |
| `pe_schedule`, `pe_schedule_rule`, `pe_schedule_target`, `pe_pending_action` | Agendamentos e retornos automáticos |
| `pe_command` | Fila e auditoria de liga/desliga (quem, quando, resultado) |
| `pe_reading` | Histórico detalhado por janela (padrão 1 min); limpo após N dias |
| `pe_energy_hour` | Resumo horário de consumo e temperatura (guardado para sempre; base dos relatórios) |
| `pe_live_status`, `pe_master_status` | Estado ao vivo para telas remotas |
| `pe_event` | Eventos e alarmes |
| `pe_setting`, `pe_engine` | Parâmetros e exclusividade do coletor |

**Ver o banco do sistema antigo** (somente leitura): *Configurações → Ver tabelas existentes no
SQL Server*, ou na linha de comando
`python ferramentas\inspecionar_banco.py --servidor "PC\SQLEXPRESS" --banco NomeDoBanco`. Isso gera
um `.txt` com tabelas, colunas e quantidade de linhas.

## Mapa de registradores (importante)

A WOONYOUNG não publica o mapa Modbus do WYES IoT SSR, ou seja, em qual endereço ficam tensão,
corrente, potência, kWh, temperatura e o relé. Por isso o mapa é **configurável na tela**
(*Cadastro → Perfis de comunicação*) e vem com um **mapa inicial NÃO confirmado**.
Para descobrir o mapa real, há quatro caminhos (do mais rápido ao mais trabalhoso):

1. **Descobrir o mapa automaticamente** (*Diagnóstico → passo 3*, ou *Cadastro → Masters → Descobrir
   mapa*). Escolha um equipamento **ligado e funcionando** e clique em *Começar*. O app:
   - acha as faixas de endereços que o módulo responde (funções 03, 04, 01 e 02);
   - lê tudo várias vezes com o equipamento ligado e, de preferência, **desligado**: o app desliga
     por uns 15 s e religa sozinho, ou você desliga pela chave da máquina quando ele pedir;
   - reconhece cada medida pelo comportamento: a tensão fica perto de 127/220/380 V; a corrente e a
     potência caem para zero ao desligar, e a potência acompanha tensão × corrente; o contador de
     energia só sobe e no ritmo da potência; a temperatura fica estável entre 5 e 130 °C;
   - mostra o valor de agora de cada medida (confira com o visor ou um alicate; a escala pode ser
     trocada ali mesmo) e explica por que o consumo aparecia zerado, se o mapa antigo estava errado;
   - aplica ao cadastro com um clique, guardando uma cópia do mapa anterior. Também grava um
     relatório com todas as leituras (`logs\descoberta_*.txt`): mande esse arquivo se precisar de ajuda.
2. **Pedir ao fornecedor/integrador** a tabela Modbus do WYES IoT SSR (ou o manual).
3. **Diagnóstico → Ler registradores à mão**: leia 40–60 endereços de um slave com função 03 e depois 04,
   ligue e desligue a carga e veja o que muda (destacado em amarelo). Compare com o visor ou um
   alicate amperímetro para achar a escala.
4. **Copiar o que o sistema antigo faz**: instale o Wireshark no PC servidor, filtre
   `ip.addr == <IP do master>` e capture alguns minutos do *gathering* antigo. Os pedidos mostram
   função, Unit ID e endereços exatos. Para RTU sobre TCP, use *Decode As → Modbus/RTU*.

**Módulo que só mede corrente:** se não houver potência medida, o perfil pode calcular a potência
pela corrente (*Cadastro → Perfis → Potência calculada*): potência = corrente × tensão × fator de
potência. A tensão e o fator de potência lidos do módulo têm prioridade; senão valem os da tela
(ex.: 220 V e 1,0 para resistências). O assistente de descoberta liga essa opção sozinho quando é o caso.

**Numeração dos endereços (começa em 0 ou em 1):** o pacote Modbus conta os registradores a partir
do 0, mas manuais, o sistema antigo e o Modbus Poll ("base 1") costumam contar a partir do 1. Se o
mapa foi digitado com os números do manual, o app lê o registrador vizinho: a temperatura ou o consumo
vêm "trocados" ou faltando. Em *Cadastro → Perfis → Numeração dos endereços*, escolha "Começa em 1" e
o app passa a ler um endereço antes, sem redigitar nada. O *Diagnóstico* tem a mesma opção (segue o
perfil do master escolhido) para comparar a tabela do leitor com o manual.

**Equipamento trifásico (ex.: forno):** o módulo tem uma medição de corrente por fase. Marque
*Corrente — medição 2* e *medição 3* no perfil: a corrente do equipamento passa a ser a **soma** das
medições (o detalhe do equipamento mostra cada uma). Lendo só a primeira, um forno que puxa 50–60 A
aparecia com 7–12 A. Para a potência calculada, marque também *Equipamento trifásico*: potência =
1,73 × tensão entre fases × média das correntes × fator de potência. O assistente de descoberta
reconhece as três medições (três valores parecidos, lado a lado, que caem juntos ao desligar).

**Consumo (kWh):** vem da diferença do contador de energia do módulo. Se o contador ficar parado
enquanto a potência mostra consumo (endereço errado no mapa), o app passa a calcular pela potência e
registra um aviso no log. Contadores de pouca resolução (que andam de 0,1 em 0,1 kWh) são aceitos.

Se nenhum dos dois protocolos responder (Modbus TCP ou RTU sobre TCP), o master usa um protocolo
proprietário. Nesse caso a captura do caminho 4 é necessária para escrever um driver específico; a
camada `device/` foi feita para isso.

## ezTCP Manager

Para instalar não é preciso mais: o "Procurar na rede" acha os módulos, a porta e o protocolo. O ezTCP
Manager só continua necessário para **trocar o IP** de um módulo (raro), porque o protocolo de
configuração da Sollae não é público e um erro deixaria o módulo inacessível.


O ezTCP (Sollae) é a placa de rede dentro do master. O ezTCP Manager serve só para mudar a
configuração de **rede** dessa placa (IP, máscara, gateway, porta). Não é necessário no dia a dia.
O protocolo de configuração dele é fechado e não documentado, então este app **não grava**
configurações de rede no módulo (um erro deixaria o equipamento inacessível). O Diagnóstico explica
o passo a passo para quando for preciso trocar um IP.

## Para desenvolvedores

**Baixar o código:** `git clone https://github.com/epilefm/predict_eye.git`. As pastas `.venv`,
`build`, `dist` e `dados` não vão para o GitHub: são recriadas pelos scripts abaixo.

**Rodar pelo código-fonte** (precisa de Python 3.10+ e internet): `instalar.bat` cria o ambiente
`.venv`; depois use `iniciar.bat` ou `demo.bat`.

**Testes:**

```
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

Os testes usam o servidor do `pymodbus` como referência independente, simuladores com falhas
injetadas e SQLite. O SQL específico do SQL Server é validado por compilação, mas **não foi
executado contra um SQL Server real** nesta máquina. Faça o primeiro uso em produção acompanhando
os logs (`C:\ProgramData\PredictEye\logs`).

**Interface:** tema e componentes em `predicteye/ui/theme.py` (cores, folha de estilo),
`icons.py` (ícones de traço, desenhados por código) e `components.py` (controle segmentado, abas,
multi-seleção, cartão de indicador, campo numérico compacto). O app força o tema **claro**: no modo
escuro do Windows, o Qt pintaria de preto as partes sem estilo. As preferências de tela de cada
usuário (visualização, filtros) ficam no registro, em `HKCU\Software\PredictEye`.

**Gerar o instalador:** `gerar_instalador.bat` (ou `python ferramentas\gerar_instalador.py`). Precisa do
Inno Setup 6 (`winget install JRSoftware.InnoSetup`). O script roda os testes, desenha o ícone e as
imagens do instalador, gera o executável com o PyInstaller, faz o autoteste do `.exe`
(`--verificar`), abre todas as telas do `.exe` em modo demonstração e só então gera o `.zip` portátil
e o instalador em `dist\`. O ícone é desenhado por código (`predicteye/ui/brand.py`): um olho cuja
íris é o símbolo de liga/desliga.

| Opção do `PredictEye.exe` | Uso |
|---|---|
| (nenhuma) | Abre o app |
| `--demo` | Demonstração com simuladores |
| `--bandeja` | Abre direto na bandeja (usado ao entrar no Windows) |
| `--servico` | Só a coleta, sem janela (usado pela tarefa "PredictEye Coleta") |
| `--verificar` | Confere a instalação e grava `logs\verificacao.txt` |
| `--versao` | Mostra a versão |
