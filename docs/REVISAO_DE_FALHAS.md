# Revisão de falhas — o que pode dar errado e o que o sistema faz

Cada linha foi simulada. A coluna "Teste" aponta o teste automático que reproduz a situação.
Rode todos com `python -m pytest`.

## Rede e módulos

| Situação | Comportamento | Teste |
|---|---|---|
| Master desligado / cabo solto / IP errado | Depois de N falhas seguidas (padrão 3), o master fica "Sem comunicação", com alarme na tela e na bandeja. Reconecta sozinho com espera crescente (até 30 s). | `test_engine::test_master_down_and_reconnect` |
| Um slave para de responder | Só ele fica offline e os outros seguem normais. Ele passa a ser consultado a cada 30 s, para não atrasar o ciclo. Ao voltar, o evento "voltou a responder" é registrado. | `test_engine::test_slave_offline_then_back` |
| Resposta chega atrasada (rede lenta, conversor ocupado) | É descartada. No TCP, pelo ID de transação; no RTU, limpando o buffer antes de cada pedido. Um valor nunca vai para o equipamento errado. | `test_modbus::test_late_response_is_discarded` |
| Conexão derrubada pelo módulo | O próximo pedido reconecta sozinho. | `test_modbus::test_connection_refused_and_drop` |
| Protocolo errado (TCP × RTU) | Nada trava. O diagnóstico detecta o protocolo certo. O master aparece como "Conectado, slaves sem resposta" com a dica do que conferir. | `test_modbus::test_wrong_framing_is_detected` |
| Master responde "slave não respondeu" (exceção 10/11) | Tratado como slave offline, não como erro de mapa. | `test_modbus::test_gateway_exception_maps_to_timeout` |
| Endereço do mapa errado (exceção 2) | O equipamento aparece "Erro de leitura": ele responde, mas o mapa não confere. | `worker._read_one` |
| ezTCP aceita só uma conexão | Só um coletor por vez (trava no banco). O diagnóstico e a detecção de slaves pausam a coleta daquele master enquanto testam. | `test_engine::test_second_engine_is_refused` |
| Slave inexistente cadastrado | Fica offline sem atrapalhar os outros. | `test_engine::test_config_reload_adds_equipment_while_running` |

## Comandos (ligar/desligar)

| Situação | Comportamento | Teste |
|---|---|---|
| Relé não obedece (travado, mapa de escrita errado) | O comando é enviado e o estado é lido de volta. Se não bater, aparece como **falha** ("o relé continua ligado"), nunca como sucesso. | `test_modbus::test_relay_verify_detects_stuck_relay` |
| Comando para equipamento offline | Falha rápida com mensagem clara, registrada na auditoria. | `test_engine::test_slave_offline_then_back` |
| Clique duplo ou dois comandos iguais | O segundo é recusado ("já existe um comando igual na fila"). Os botões ficam bloqueados enquanto há comando em andamento. | `test_engine::test_live_values_and_manual_command` |
| Ligar a linha inteira | Um equipamento por vez, com intervalo configurável (padrão 1 s), para evitar pico de partida. | `engine._dispatch_loop` |
| Comando pedido em outro PC | Vai pela tabela `pe_command` e cada pedido é executado uma única vez. Pedidos com mais de 10 min (coletor parado) expiram em vez de executar atrasados. | `test_engine::test_remote_command_through_database`, `test_db::test_command_queue_claim_once` |
| Comandos bloqueados nas configurações | Nada é acionado (nem por agendamento), com faixa de aviso permanente. | `test_engine::test_commands_disabled_setting` |
| Equipamento "somente monitoramento" | O botão fica desativado e o motor recusa o comando mesmo se ele chegar. | `worker._execute` |

## Agendamentos

| Situação | Comportamento | Teste |
|---|---|---|
| "Desligar segunda 05:00 e religar após 3 h" | O retorno é gravado no banco (`pe_pending_action`), então sobrevive a reinício do PC. | `test_engine::test_schedule_with_revert_and_misfire` |
| PC/coletor desligado no horário | Executa ao voltar se o atraso for menor que a tolerância (padrão 10 min). Se for maior, não executa e registra "não foi executado". Isso evita, por exemplo, desligar máquinas de manhã por um agendamento da noite anterior. | idem |
| Retorno automático vencido com o coletor parado | Executa se o atraso for menor que 12 h (configurável); senão expira com aviso. | `scheduler._run_pending` |
| Relógio do PC volta (ajuste de hora) | Não repete execuções já feitas. | `test_engine::test_schedule_with_revert_and_misfire` |
| Dois agendamentos com ações opostas no mesmo minuto | O editor mostra o conflito antes de salvar. | `test_schedule::test_conflicts_detected` |
| Dia 31 / último dia do mês | O dia 31 só ocorre em meses com 31 dias; a opção "último dia do mês" cobre fevereiro, abril etc. | `test_schedule::test_monthly_last_day_and_31` |
| Operador religa na mão durante uma parada agendada | O agendador não "briga": o modelo é por eventos, como o Agendador do Windows. | desenho |
| Manutenção geral | "Pausar todos os agendamentos": nada automático acontece, com faixa de aviso. | `scheduler.tick` |

## Banco de dados

| Situação | Comportamento | Teste |
|---|---|---|
| SQL Server cai durante a coleta | As leituras ficam em memória (até ~300 mil) e são gravadas quando o banco volta. O resumo horário **não conta em dobro**: cada lote é gravado inteiro ou não é gravado. | `test_engine::test_recording_survives_database_outage` |
| Banco fora ao abrir o app | Tela de conexão com a mensagem traduzida e as opções "Configurar banco", "Tentar de novo" e "Sair". A janela nunca congela. | `test_ui::test_gui_survives_database_failure` |
| Servidor/senha/banco errado | Mensagens em português ("Servidor não encontrado…", "Usuário ou senha recusados…"). | `test_db`, `ferramentas/inspecionar_banco.py` |
| Contador de energia do módulo zera ou dá salto absurdo | O salto é descartado e o consumo é calculado pela potência no tempo. Um buraco sem leitura não "inventa" consumo. | `test_energy` |
| Histórico cresce por anos | O detalhado é apagado após N dias (padrão 365), em lotes no SQL Server; o resumo horário é pequeno e fica para sempre. | `repo.purge_old` |
| Comparação de DATETIME no SQL Server | A trava do coletor compara só o token (texto), evitando o problema de precisão DATETIME × DATETIME2. | `test_db::test_lease_exclusive` |
| Tipos do SQL Server | NVARCHAR(max) em vez de NTEXT (obsoleto); agrupamentos sem parâmetros (o GROUP BY precisa ser idêntico ao SELECT). | `test_db::test_mssql_ddl_and_report_sql_compile` |
| config.json corrompido | É renomeado para `.corrompido.json` e o app recomeça pela configuração padrão. A gravação é atômica. | `test_db::test_local_config_corrupted_file` |
| Pasta sem permissão (Program Files) | Usa `C:\ProgramData\PredictEye`. | `paths.data_dir` |

## Interface e operação

| Situação | Comportamento | Teste |
|---|---|---|
| Tela remota com a coleta parada | Não mostra "ligado" com dado velho: os equipamentos ficam "aguardando", com o horário do último dado, e os comandos ficam bloqueados. | `test_ui::test_remote_mode_reads_database_and_sends_commands` |
| Fechar a janela por engano | Continua coletando na bandeja. Para sair de vez, é preciso confirmar que a coleta vai parar. | `MainWindow.closeEvent` |
| Abrir o app duas vezes no mesmo PC | O segundo avisa que já está aberto na bandeja. | `ui/app.py` (QLockFile) |
| Outro PC assume a coleta | Este para de falar com os módulos sozinho e vira tela remota. | `engine._heartbeat` |
| Entradas inválidas no cadastro | Mensagens no formulário: IP incompleto, porta fora da faixa, slave repetido, endereço já usado por outro master. | `test_ui::test_master_dialog_rejects_invalid_input`, `test_db::test_validations` |
| Sair do agendamento com alterações não salvas | O app pede confirmação. | `MainWindow.go` |
| Toda operação de banco/rede | Roda fora da thread da tela, então a janela não congela. | `ui/tasks.py` |

## Instalação, executável e início automático

| Situação | Comportamento | Teste |
|---|---|---|
| PC sem internet | O instalador é um arquivo só, com tudo dentro: Python, Qt e o runtime do Visual C++. | `gerar_instalador.py` (autoteste do `.exe`) |
| Windows 7/8 ou 32 bits | O instalador recusa com mensagem clara (exige Windows 10+ de 64 bits), em vez de instalar algo que não abre. | `installer.iss` (`MinVersion`, `ArchitecturesAllowed`) |
| Algum arquivo faltando no executável | O build roda `PredictEye.exe --verificar` e abre as 7 telas do `.exe` em modo demonstração. Se algo faltar, o instalador não é gerado. | `gerar_instalador.py` |
| App aberto como administrador (ou pelo final do instalador) | A pasta de dados continua `C:\ProgramData\PredictEye`, nunca a pasta do programa. Assim o app, o serviço e todos os usuários usam a mesma configuração. | `test_packaging::test_installed_exe_always_uses_programdata` (e conferido com o `.exe` instalado) |
| Outro usuário do Windows abre o app | O instalador libera a pasta de dados para todos os usuários do PC. Se mesmo assim não der para gravar, o app usa a pasta do próprio usuário. | `test_packaging::test_programdata_not_writable_falls_back_to_localappdata` |
| Atualizar com o app ou o serviço abertos | O instalador para o serviço, fecha o app, troca os arquivos (apagando as bibliotecas antigas) e religa o serviço. Não pede reinício do Windows. | testado: instalação silenciosa por cima do app aberto |
| Desinstalar | Remove programa, atalhos, tarefa do serviço e entrada do Windows. Mantém a configuração e os dados, e avisa onde ficaram. | testado: desinstalação silenciosa |
| Cópia portátil (pendrive) | Os dados ficam na pasta `dados`, ao lado do `.exe`. Pasta somente leitura → usa ProgramData. | `test_packaging::test_portable_copy_keeps_data_next_to_exe` (e conferido com o `.zip`) |
| Tarefa do Windows encerrada no 3º dia | O `schtasks` padrão encerra tarefas após 72 h e não roda na bateria. A tarefa é criada por XML sem limite de tempo, na bateria, com reinício a cada 1 min se cair e prioridade normal. O XML foi registrado no Agendador real e lido de volta. | `test_packaging::test_task_xml_registers_on_this_windows` |
| Senha errada / usuário inexistente / conta sem senha | Mensagem em português com o que fazer, a partir das mensagens reais do Windows em pt-BR. A conta sem senha é orientada a usar "abrir ao entrar no Windows". | `test_packaging::test_schtasks_errors_are_translated`, `test_service_task_request_end_to_end_without_uac` |
| Usuário recusa o aviso do UAC | "A permissão de administrador foi recusada. Nada foi alterado." | `test_packaging::test_elevation_cancel_is_reported` |
| Senha a caminho do processo de administrador | Vai num arquivo temporário cifrado (DPAPI), apagado na hora. O processo elevado monta o comando sozinho: só aceita pedido cifrado, com menos de 5 min e resposta na mesma pasta. | `test_packaging::test_task_helper_rejects_tampered_request` |
| Programa trocado de pasta | A entrada "abrir ao entrar no Windows" é corrigida sozinha. A tarefa do serviço mostra o aviso "aponta para outro local". | `test_packaging::test_task_pointing_to_old_folder_is_flagged` |
| Rede ou SQL Server ainda não prontos ao entrar no Windows | Aberto na bandeja, o app tenta conectar de novo sozinho a cada 15 s (até 20 vezes), em vez de esperar um clique. | `ui/app.py` (`StartupDialog`) |
| Reiniciar o app pela tela (troca de banco) rodando pelo código-fonte | Usa o mesmo comando do atalho. Antes, `python -m predicteye` reabria o `__main__.py` solto, que não abre. | `winutil.self_command` |

## Interface (revisão do design)

| Situação | Comportamento | Teste |
|---|---|---|
| Windows no modo escuro | O app força o tema claro e uma paleta própria. Antes, as caixas de marcar ficavam pretas, com o "✓" invisível. | `test_design::test_light_theme_is_forced` |
| Campo numérico sem setinhas (Qt 6.12) | Com borda estilizada, o Qt deixava 1 px para o número, que sumia. As setinhas agora ficam com largura zero (em vez de removidas) e o texto ganha recuo. | `test_design::test_numeric_fields_show_their_value` |
| Escala "0,100000" estourando o campo | Os campos decimais mostram só as casas necessárias: 0,1, 0,01, 70, 0,75. | `test_design::test_compact_spin_has_no_trailing_zeros` |
| Digitar "0.1" com ponto | Era lido como 1, porque o ponto contava como milhar. Agora ponto e vírgula valem como decimal: na escala do mapa, o erro multiplicaria os valores por 10. | idem |
| Consumo: gráfico × tabela diferentes | Na "Última hora", o gráfico somava 40,5 kWh e a tabela 1,1 kWh (fontes e intervalos diferentes). Agora gráfico, indicadores e tabela vêm da mesma fonte e do mesmo intervalo. | `test_design::test_last_hour_chart_and_table_agree`, `test_hourly_chart_table_and_summary_agree` |
| Consumo: média por dia | Dividia pelo número errado de dias (6 em vez de 7 nos "Últimos 7 dias"). Agora usa o tempo decorrido real. | `test_design::test_summary_compares_same_elapsed_span` |
| Consumo: filtro trocado e dados antigos | Os filtros aplicam sozinhos. Uma consulta que termina depois de outra mais nova é descartada: a tela nunca mostra dados de um filtro com o título de outro. | `ConsumptionPage.refresh` (geração da consulta) |
| "Hoje" comparado com ontem inteiro | A comparação usa o mesmo trecho do período anterior (hoje até 14:30 × ontem até 14:30). Variações enormes aparecem como "23×", e não como "2.111%". | `test_design::test_summary_compares_same_elapsed_span` |
| Monitoramento com muitas linhas | Seleção de várias linhas, filtro por situação e busca por IP. Nada marcado = todas (uma linha nova aparece sozinha). | `test_design::test_monitor_line_filter_status_filter_and_list_view`, `test_multiselect_empty_means_all` |
| Lista com o painel de detalhes aberto | A coluna do nome nunca fica com menos de 200 px; se faltar espaço, aparece a rolagem lateral. | capturas de tela |
| Atributo com o mesmo nome de um método do Qt | Uma varredura automática procura `self.x` que esconda métodos do Qt (ex.: `metric`, usado no desenho). Encontrou e corrigiu um caso novo. | varredura AST (`docs`) |
| Abas recriadas sobrepostas | O seletor de abas é um só; as abas são acrescentadas a ele. | `test_design::test_tabview_has_a_single_switcher` |

## O que NÃO foi possível testar aqui

- **Hardware real WYES**: o mapa de registradores é uma suposição até ser conferido (veja o README).
- **SQL Server real**: o SQL foi validado por compilação e os erros do driver ODBC foram exercitados,
  mas a execução em um servidor real só acontece no PC da fábrica.
- **Criação da tarefa com permissão de administrador**: exige clicar no aviso do UAC, o que um teste
  automático não faz. Todo o resto do caminho foi testado: pedido cifrado, processo `--tarefa`,
  `schtasks` real, XML aceito pelo Agendador e mensagens de erro reais. Na fábrica, confira em
  *Configurações → Iniciar com o Windows* que aparece "Ativada" e, depois de reiniciar o PC, que a
  coleta está em "serviço".
- **PC com Windows 10 "limpo"**: o instalador foi testado neste Windows 11. As bibliotecas do Visual C++
  vão dentro do pacote, mas vale instalar primeiro em um PC da fábrica e rodar *Verificar instalação*.
