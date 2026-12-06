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

## Descoberta automática do mapa e consumo (1.3.0)

| Situação | Comportamento | Teste |
|---|---|---|
| Consumo zerado com a temperatura funcionando (o caso visto na fábrica) | O assistente mostra "Por que o consumo aparecia zerado", por exemplo: a potência ficou em 0 com o equipamento consumindo, ou o contador de energia ficou parado. Aplicado o mapa novo, o consumo aparece. | `test_discovery::test_unknown_map_on_input_registers_with_decoys`, `test_discovery_ui::test_wizard_finds_map_applies_it_and_power_shows_up` |
| Mapa totalmente diferente do padrão (função 04, float, 32 bits CDAB, escala 0,001) | É reconhecido pelo comportamento, não pelo endereço. | `test_discovery::test_unknown_map_on_input_registers_with_decoys` |
| Registradores "isca": valor fixo 220 (configuração), limite de alarme 60, relógio interno que só sobe | Não são confundidos com tensão, temperatura ou contador de energia. A tensão medida varia um pouco, e o contador de energia precisa parar com o equipamento desligado e andar no ritmo da potência. | idem |
| Corrente que, na escala errada, parece 89 V ou 148 V | Um valor que cai a zero ao desligar nunca é escolhido como tensão. Candidatas longe das tensões de rede precisam de mais evidência. | `test_discovery::test_current_only_module_gets_calculated_power_and_consumption` (repetido 20×) |
| Temperatura quase parada que "acompanha" a corrente num teste curto | Corrente e potência só formam par se caírem juntas ao desligar, ou se a razão entre elas for bem mais estável que cada uma. | idem |
| Módulo que só mede corrente | A potência é calculada pela corrente × tensão (medida ou nominal) × fator de potência, e o consumo deixa de ser zero. | `test_discovery::test_current_only_module_gets_calculated_power_and_consumption`, `test_derived_power_rules_and_validation` |
| Não dá para saber se um valor é corrente ou potência | A linha vem marcada "Corrente ou potência?", com a escolha na tela e a dica de conferir com o alicate ou a placa do equipamento. | `test_current_only_module…` (`ambiguous_with`) |
| Escala sugerida errada (o alicate mostra 10× diferente) | A escala é trocada na própria tabela e o valor mostrado acompanha na hora. | `test_discovery_ui::test_wizard_finds_map_applies_it_and_power_shows_up` |
| Teste sem desligar o equipamento | Funciona com certeza "média". O estado do relé não é sugerido, porque sem desligar não há prova. | `test_discovery::test_without_switching_off_current_and_power_still_pair` |
| Equipamento parado durante o teste | Nada é inventado: "Não deu para identificar a corrente nem a potência. O equipamento estava funcionando?" | `test_discovery::test_equipment_not_consuming_is_explained` |
| O app desliga o equipamento e o teste é cancelado, a janela é fechada ou dá erro no meio | O relé é religado em qualquer caso (3 tentativas). Se não conseguir, aparece um aviso vermelho para religar à mão. | `test_relay_is_switched_back_on_when_cancelled_while_off`, `test_relay_is_switched_back_on_after_an_error`, `test_discovery_ui::test_closing_mid_test_switches_equipment_back_on` |
| O comando de desligar não desliga (relé com endereço errado) | "Ao desligar, nenhuma medida caiu para zero…", com a dica de conferir o comando do relé. Se funcionou, aparece "O comando de desligar do app funcionou". | `analyze` (mensagens) |
| Liga/desliga ainda não testado, comandos bloqueados ou equipamento "somente monitoramento" | A opção "o app desliga" fica indisponível, com o motivo, e a tela sugere desligar na máquina. Antes de desligar pelo app, há uma confirmação. | `test_discovery_ui::test_app_switch_off_unavailable_when_commands_blocked` |
| Desligar pelo disjuntor do módulo em vez da chave da máquina | A instrução diz para usar a chave da máquina. Se o módulo parar de responder: "O slave parou de responder durante a leitura". | `DiscoverySession.sample` |
| Slave errado / que não responde | Falha em poucos segundos: "O slave N não respondeu. Confira o número do slave e o protocolo (TCP × RTU)". | `test_silent_slave_fails_fast_with_clear_message`, `test_discovery_ui::test_wizard_reports_unreachable_slave_on_first_page` |
| Sistema antigo (gathering) ocupando a única conexão do ezTCP | "Sem conexão com o master… se o sistema antigo estiver conectado a ele, feche-o". A coleta do próprio app fica pausada durante o teste e volta sozinha. | `test_busy_connection_points_to_the_old_system`, `test_wizard_finds_map…` (pausa e retomada) |
| Módulo com poucos endereços, ou que recusa leituras grandes | A busca acha as bordas por busca binária. Faixas só são juntadas em pedidos maiores depois de conferir que o módulo aceita. | `test_module_with_few_registers`, `test_module_that_refuses_big_reads` |
| Perfil usado por vários masters | Confirmação antes de atualizar ("todos passam a usar o mapa novo"), com cópia de segurança do mapa anterior. Opção de criar um perfil só para aquele master. | `test_discovery_ui::test_wizard_finds_map…` (cópia "antes da descoberta") |
| Contador de energia parado enquanto a potência mostra consumo | Depois de 250 Wh sem o contador andar, o consumo passa a vir da potência, incluindo o que ficou para trás. Fica um aviso no log. Se o contador voltar a andar, o salto não é somado duas vezes. | `test_energy::test_stuck_counter_switches_to_power_and_credits_the_backlog` |
| Contador de pouca resolução (anda de 0,1 em 0,1 kWh) | **Defeito encontrado e corrigido:** cada degrau de 100 Wh era descartado como "salto impossível", e o consumo ficava quase zerado (40 Wh em vez de 2.400 Wh em 2 horas). Agora o limite considera o consumo acumulado desde o último degrau. | `test_energy::test_low_resolution_counter_is_not_called_stuck_and_never_double_counts` |
| Perfil salvo antes da 1.3.0 | Abre normalmente, com "potência calculada" desligada. Salvar o perfil na tela não apaga mais as observações. | `test_discovery::test_old_profile_json_still_loads` |

## Ligado/desligado e telas (1.4.0)

| Situação | Comportamento | Teste |
|---|---|---|
| Equipamento ligado aparecendo como "Desligado" (visto na linha 13) | **Causa:** o estado vinha só da leitura do relé, e o endereço do "estado do relé" no perfil (mapa inicial, não confirmado) não confere com o módulo. Agora, se o relé diz desligado mas há consumo, o equipamento aparece como "Ligado · relé não confere", com um aviso em Eventos que aponta o "Descobrir mapa". | `test_onoff_state::test_wrong_relay_address_still_shows_on_and_commands_work`, `test_mismatch_shows_on_warns_once_and_clears` |
| Botão "Desligar" bloqueado no painel de detalhes quando a leitura do relé dizia desligado | **Defeito corrigido:** o equipamento ligado não podia ser desligado pelo painel. Os botões (cartão, lista e painel) agora seguem o estado mostrado. | idem (`is_on`) |
| Comando funcionou, mas a leitura do relé (endereço errado) não confirma | Confirmado pelo consumo: "Ligado — confirmado pelo consumo (2.000 W)…", com a dica de conferir o mapa. | `test_wrong_relay_address_still_shows_on_and_commands_work` |
| Comando que realmente não funcionou | Continua sendo falha. Um sucesso só é dado com confirmação do relé ou do consumo. | `test_command_that_really_fails_is_still_reported_as_failure` |
| Uma medida errada no mapa faria um equipamento desligado parecer ligado | Com corrente e potência disponíveis, as duas precisam indicar consumo. Uma só, lendo um número qualquer, não muda o estado. | `test_effective_state` |
| Relé ligado com a máquina parada | "Ligado · sem consumo": não é confundido com desligado. | `test_effective_state`, `test_mismatch_shows_on…` |
| Achar rápido o que precisa de atenção | O indicador "Atenção" soma sem comunicação, alarmes, erros de leitura e "relé não confere". Um clique filtra só esses equipamentos. O filtro de situação virou botões com contagem (um clique, sem abrir lista). | `test_design::test_monitor_line_filter_status_filter_and_list_view` |
| Saber se o desligamento automático vai acontecer | O indicador "Próxima ação automática" mostra o próximo ligar/desligar programado (ou "Pausados" / "Nenhum agendamento"). Um clique abre os agendamentos. | `test_design::test_monitor_next_automatic_action_card` |
| Banco fora do ar | O indicador "Consumo hoje" mostra "Banco indisponível agora". O resto da tela continua ao vivo. | `MonitorPage._refresh_slow_kpis` |
| Consumo: escolher período com menos cliques | Atalhos de um clique (Hoje, Ontem, 7 dias, Este mês, Este ano), sincronizados com a lista completa. | `test_design::test_consumption_quick_periods_sync_with_list` |

## Liga/desliga no módulo real e perfis (1.5.0)

Casos vistos na fábrica em 03/12/2026 (SMD-14, módulo único, RTU sobre TCP; linha 13 com 23 slaves).

| Situação | Comportamento | Teste |
|---|---|---|
| Comando "aceito" (o módulo responde OK), mas a máquina não desliga | Módulos com **trava de escrita** ignoram o comando enquanto ela está fechada. O comando agora pode destravar antes (função 06, endereço e valor configuráveis). | `test_relay_command::test_without_unlock_the_command_is_acked_but_ignored_and_with_unlock_it_works` |
| Descobrir o comando certo sem arriscar o módulo | Teste guiado no passo 5: guarda os valores atuais, envia, pergunta "obedeceu?". **Não** → devolve os valores originais (comando e trava). **Sim** → salva no perfil, e o motor passa a ligar/desligar com o comando salvo. | `test_relay_command::test_guided_test_undo_then_save_and_engine_uses_the_command` |
| Módulo sem coils (função 01 recusada) com o "estado do relé" configurado na 01 | **Defeito corrigido:** a confirmação do comando falhava e o comando era dado como falho. Agora o comando aceito sem como confirmar fica "sem leitura de confirmação". | `test_relay_command::test_module_without_coils_does_not_fail_the_command_or_the_readings` |
| Um endereço do perfil recusado pelo módulo derrubava o ciclo inteiro (temperatura some) | **Defeito corrigido:** cada bloco é lido à parte, e só a medida recusada fica de fora, com aviso no log e no painel. | idem |
| Mapa do SMD-14 aplicado ao perfil usado também pela linha 13 (655 W em todos os cartões, temperatura 0,0) | O "Descobrir mapa" cria, por padrão, um perfil novo para o master testado. Atualizar o perfil compartilhado só com escolha explícita e aviso. "Usar em vários masters…" atribui um perfil a vários masters de uma vez. | `test_discovery_ui::test_wizard_default_creates_new_profile_for_this_and_chosen_masters`, `test_relay_command::test_assign_profile_to_many_masters` |
| Reconhecimento enganado por lixo esporádico (o mesmo 4 e 600 em 3 de 121 leituras viraram "corrente" e "potência") | Corrente e potência precisam aparecer na maioria das leituras, o par precisa de amostras suficientes e a variação é medida nas mesmas leituras. | `test_discovery::test_real_single_module_readings_are_not_misread` (com as leituras reais) |
| "Tensão" num byte de configuração (25344 ↔ 25600 = 99 ↔ 100) | Registrador em que só o byte alto muda não é tensão. Uma tensão constante o teste inteiro também não (é configuração). | idem |
| "Fator de potência" na cópia da temperatura (FC04 131 = FC04 6) | O módulo repete os endereços a partir do 125. Cópias de um registrador já usado são ignoradas, e a temperatura que o mapa já lia certo é reservada antes de procurar a tensão (355 = 35,5 °C também "parece" 355 V). | idem |
| Pico esporádico enorme fazia um registrador "cair a zero ao desligar" | A regra de queda usa o valor típico ligado (percentil 75), não a média. | idem |
| Conferência do mapa: "o endereço 48 não existe" só porque a primeira rodada falhou | Rodadas que falharam são puladas; "não existe" só quando nenhuma rodada leu o endereço. | idem |

## Procurar módulos na rede (1.6.0)

| Situação | Comportamento | Teste |
|---|---|---|
| Instalar sem o ezTCP Manager | "Procurar na rede" acha os módulos (portas comuns: 502, 1470, 4001, 5000, 8000, 10001), detecta o protocolo e os slaves e cadastra linhas, masters e equipamentos. Só lê. | `test_netscan::test_scan_finds_modules_protocol_and_slaves`, `test_dialog_registers_lines_masters_and_equipment` |
| Master já cadastrado (a coleta pode estar conectada nele) | Não é nem conectado durante a busca: aparece como "já cadastrado". | `test_scan_skips_masters_already_registered` |
| Porta aberta que não é Modbus (ou ocupada por outro programa) | "porta aberta, mas não respondeu Modbus (ou está ocupada por outro programa)". Não é cadastrada. | `test_open_port_that_is_not_modbus_is_reported` |
| Faixa digitada errada ou grande demais | Mensagem com exemplos (192.168.20.1-254, 192.168.20.0/24). Limite de 4.096 endereços. | `test_parse_range_formats_and_errors` |
| Dois módulos com o mesmo nome no padrão | Recusa e pede {ip} ou {final} no nome. | `NetworkScanDialog._save` |
| Módulo ocupado pelo sistema antigo | Não aparece. A tela avisa para fechar o sistema antigo e procurar de novo. | texto da tela |

## Aprender com o sistema antigo (1.7.0)

| Situação | Comportamento | Teste |
|---|---|---|
| Descobrir o comando sem gravar nada no módulo | Escuta passiva (soquete "raw" do Windows) dos pedidos do sistema antigo. O desligar e o ligar são comparados: o endereço gravado com valores diferentes é o comando, e o gravado igual antes dele é a trava. | `test_learn::test_learn_unlock_plus_run_stop`, `test_learn_dialog_end_to_end_with_simulated_old_system` |
| Modbus TCP ou RTU sobre TCP, vários quadros no mesmo pacote, coil (05), escrita múltipla (15/16) | Tudo decodificado. Quadro RTU com CRC errado é descartado. | `test_decode_*`, `test_garbage_and_other_ports_are_ignored` |
| Só o eco do módulo foi visto (a escuta não pegou o pedido) | O eco da escrita (05/06) traz o endereço e o valor: basta para aprender. | `test_learn_ignores_other_equipment_and_nothing_seen` |
| Outros equipamentos comandados ao mesmo tempo | Vale o (master, slave) que mais recebeu escritas ao desligar. | idem |
| Só desligou (pulou o ligar) | O comando sai do desligar. O valor de ligar é deduzido e marcado "confira com o teste do passo 5". | `test_learn_coil_command_and_only_off` |
| Sem permissão de administrador / aviso do UAC recusado | "A escuta precisa de permissão de administrador" ou "A permissão de administrador foi recusada". Nada é alterado. | `test_capture_without_admin_explains_it`, `test_learn_dialog_reports_capture_error` |
| Firewall bloqueando, ou sistema antigo parado | Contadores ao vivo (pacotes vistos, mensagens Modbus) e dica do que conferir depois de 12 s. | `LearnDialog._update_hint` |
| Coleta do Predict Eye ocupando a conexão do módulo | A coleta de todos os masters fica pausada durante o aprendizado e volta sozinha (inclusive se a janela for fechada). | `test_learn_dialog_end_to_end_with_simulated_old_system` |
| O processo de administrador gravando onde não deve | Ele só aceita gravar o arquivo `escuta_*.jsonl` numa pasta existente. | `test_cli_only_writes_the_capture_file` |
| Módulo do comando aprendido ainda não cadastrado | "Cadastre-o (Procurar na rede) e escute de novo". O botão de salvar fica desativado. | `LearnDialog._analyze` |

## Revisão de robustez: travamentos, coleta e banco (1.8.0)

Duas revisões: uma automática (código da 1.7.0) e uma manual (o app inteiro), procurando o que pudesse
parar a coleta, congelar a tela ("não respondendo") ou crescer sem limite.

| Situação | Antes | Agora | Teste |
|---|---|---|---|
| Erro inesperado num ciclo de coleta (dado estranho do módulo) | A coleta daquele master parava de vez (sem leitura e sem liga/desliga, inclusive agendado) até reiniciar o app | O erro vai para o log, a coleta espera alguns segundos e continua; um vigia recria qualquer coleta parada a cada 15 s | `test_robustez::test_unexpected_error_in_a_cycle_does_not_stop_collection`, `test_watchdog_revives_a_dead_collector` |
| Desligar agendado que falha por comunicação (rede piscou, coleta pausada num diagnóstico) | Tentava uma vez só: o equipamento ficava ligado | Nova tentativa a cada 30 s dentro da tolerância; aviso em Eventos se não conseguir. Falhas que não adianta repetir (somente monitoramento, comandos bloqueados) não são repetidas | `test_failed_scheduled_command_is_retried_until_it_works`, `test_scheduled_off_survives_a_communication_glitch` |
| SQL Server travado ou rede caída NO MEIO de uma consulta | Sem limite: a gravação (e junto os agendamentos) podia esperar para sempre | Cada consulta tem limite de 45 s; espera por conexão livre, 20 s | `test_every_sql_server_connection_gets_a_query_timeout` |
| Banco lento atrasando agendamentos | Agendamentos e gravação na mesma linha de trabalho | Agendamentos numa linha própria | `test_engine::test_schedule_with_revert_and_misfire` |
| Botão "Parar coleta" / "Iniciar coleta" com o banco lento | A janela congelava até ~20 s | Roda fora da tela; a janela continua respondendo | `MainWindow.set_engine` |
| Fechar o app com o banco lento | Janela visível "não respondendo" enquanto a coleta encerrava | A janela some na hora; o encerramento continua por trás | `app.run_gui` |
| PC com 2 ou 4 núcleos | Só 2–4 linhas de trabalho: uma escuta longa ou um "desligar linha" podiam deixar a tela sem atualizar | Mínimo de 8 linhas; trabalhos longos (descoberta, escuta, busca na rede, detectar slaves, desligar/ligar linha) em linha própria | `test_long_jobs_use_their_own_thread_and_the_pool_has_a_minimum` |
| "Desligar linha" com a tela em outro PC | 2 consultas por segundo POR equipamento (46/s numa linha de 23) | Uma consulta por segundo para todos | `test_get_commands_in_one_query` |
| Cliques rápidos em vários cartões | Uma consulta de histórico por clique | Só o último clique consulta (250 ms) | `DetailPanel.show_equipment` |
| Escuta do sistema antigo numa fábrica grande | Gravava cada leitura: ~90 MB em 15 min e centenas de milhares de itens na tela | Leitura repetida só é gravada se mudar (ou a cada 30 s); memória da tela limitada | `test_repeated_reads_are_throttled_in_the_capture_file` |
| Pacote estranho na rede durante a escuta | Derrubava a escuta inteira | Pacote ignorado | `test_odd_packets_never_crash_the_decoder` |
| Placa de rede virtual (VPN/Hyper-V) | Impedia a escuta nas outras placas | Pulada, com aviso | `test_unusable_network_adapter_is_skipped` |
| Contador de vida que o sistema antigo grava sozinho | Podia ser aprendido como o "comando" | Escritas periódicas são ignoradas; mais de um candidato → "confira" | `test_periodic_heartbeat_writes_are_not_taken_as_the_command` |
| Sistema antigo que comanda pela função 16 | Era salvo como função 06 (o módulo podia recusar) | Mantém a 16 (agora suportada no comando) | `test_multi_register_write_keeps_function_16`, `test_function_16_command_reaches_the_module` |
| Linha do arquivo de escuta lida pela metade | Perdida para sempre (o comando podia sumir) | Lida no próximo ciclo; leitura por partes | `test_read_events_keeps_partial_lines_and_bad_bytes_for_later` |
| Respostas Modbus TCP fora de ordem | Endereço errado no resumo das leituras | Casadas pelo número da transação | `test_modbus_tcp_responses_out_of_order_are_matched_by_transaction` |
| Escuta com a coleta rodando como serviço | Dizia que pausava, mas não pausava (e confundia as escritas do serviço com as do sistema antigo) | Avisa e não deixa começar até parar o serviço | `test_learn_dialog_blocks_when_collection_runs_elsewhere_and_detects_timeout` |
| Escuta que acaba pelo tempo máximo | A tela ficava "Escutando…" com a coleta pausada | Avisa e devolve a coleta | idem |
| Comando por coil com polaridade invertida | O estado aparecia ao contrário e todo comando "falhava" | Sem leitura do estado nesse caso (nunca ao contrário) | `test_relay_state_rules_when_saving_a_command` |
| Salvar um comando com um retorno de relé já mapeado | O retorno real era trocado pelo eco do comando | O retorno real é mantido | idem |
| Relatórios e escutas antigos | Acumulavam na pasta de logs para sempre | Apagados após 60 dias (os logs do app já são rotativos) | `test_old_reports_are_cleaned` |

## Numeração dos endereços e equipamentos trifásicos (1.9.0)

Dois achados no teste da fábrica: o mapa digitado com os números do sistema antigo (que conta a partir
do 1) fazia o app ler o registrador vizinho, e o forno trifásico tem uma medição de corrente por fase,
das quais só a primeira era lida.

| Situação | Antes | Agora | Teste |
|---|---|---|---|
| Mapa digitado com a numeração do manual / sistema antigo (registrador 1 = endereço 0) | O app lia o endereço seguinte: temperatura ou consumo "trocados" ou faltando | Opção *Numeração dos endereços* no perfil: com "começa em 1", o app desconta 1 em toda leitura e comando | `test_fases_numeracao::test_base_1_reads_and_commands_the_same_registers`, `test_typing_base_1_numbers_in_a_base_0_profile_reads_the_neighbour` |
| Comparar o leitor do Diagnóstico com o manual | A tabela só mostrava a numeração do protocolo | Mesma opção no Diagnóstico (passos 4 e 5), seguindo o perfil do master; trocar só muda os números mostrados, não os registradores | `test_relay_command::test_guided_test_and_reader_in_base_1_numbering` |
| Comando salvo pelo teste guiado ou aprendido do sistema antigo num perfil "começa em 1" | — | Convertido para a numeração do perfil (+1), e o motor manda o mesmo registrador | `test_with_relay_command_converts_from_the_packet_numbering` |
| Forno trifásico (uma corrente por fase) | Só a medição 1 era lida: 7–12 A em vez de 50–60 A | *Corrente — medição 2 e 3*: a corrente é a soma; o detalhe mostra cada fase | `test_three_measurements_are_summed`, `test_live_state_keeps_the_parts_for_the_screen` |
| Potência calculada pela corrente num trifásico | 220 V × corrente de uma fase (errado) | *Equipamento trifásico*: 1,73 × tensão entre fases × média das correntes × FP; uma fase sem leitura não zera o cálculo | `test_power_from_three_phase_currents` |
| Descobrir mapa num forno trifásico | Achava uma corrente só, ou confundia duas fases com "corrente × potência" | Reconhece as 3 medições (parecidas, lado a lado, caem juntas) e liga o cálculo trifásico | `test_discovery_finds_the_three_phases_of_an_oven`, `test_discovery_ui::test_wizard_three_phase_oven_sums_the_phases` |
| Monofásico em 127 V (corrente, potência e FP com números parecidos) | — | Não é confundido com trifásico: o terceiro valor que bate com o fator de potência desfaz a dúvida | `test_single_phase_127v_is_not_mistaken_for_three_phases` |
| Perfis salvos por versões anteriores | — | Continuam iguais: começam em 0, monofásicos | `test_old_profiles_load_as_base_0_single_phase` |

## O que NÃO foi possível testar aqui

- **Escuta passiva no PC real**: o "Aprender com o sistema antigo" foi testado com pacotes montados e com um
  sistema antigo simulado. A escuta de verdade exige administrador e uma placa de rede real, o que não dá para
  testar aqui. Na fábrica, os contadores ao vivo mostram na hora se ela está funcionando.
- **Hardware real WYES**: o mapa de registradores é uma suposição até ser conferido. A descoberta
  automática foi testada contra simuladores com vários mapas diferentes. No módulo real, o relatório
  `logs\descoberta_*.txt` mostra exatamente o que foi lido, se algo não for reconhecido.
- **SQL Server real**: o SQL foi validado por compilação e os erros do driver ODBC foram exercitados,
  mas a execução em um servidor real só acontece no PC da fábrica.
- **Criação da tarefa com permissão de administrador**: exige clicar no aviso do UAC, o que um teste
  automático não faz. Todo o resto do caminho foi testado: pedido cifrado, processo `--tarefa`,
  `schtasks` real, XML aceito pelo Agendador e mensagens de erro reais. Na fábrica, confira em
  *Configurações → Iniciar com o Windows* que aparece "Ativada" e, depois de reiniciar o PC, que a
  coleta está em "serviço".
- **PC com Windows 10 "limpo"**: o instalador foi testado neste Windows 11. As bibliotecas do Visual C++
  vão dentro do pacote, mas vale instalar primeiro em um PC da fábrica e rodar *Verificar instalação*.
