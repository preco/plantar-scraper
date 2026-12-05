# Agendador externo — cron-job.org (plano B do cron do GitHub)

> Preparado em 2026-12-05. Usar somente se o cron do GitHub Actions continuar
> sem disparar (teste decisivo: tick das 18:47 -03). O `schedule:` do workflow
> fica no arquivo como backup — não precisa remover.
>
> ATUALIZAÇÃO 2026-12-05 ~19:22 -03: o agendador JÁ ESTÁ ATIVO. Job criado:
> "Scraper Plantar Agronomia — trigger" (ID 9018386), cron "7,27,47 * * * *"
> (fuso America/Sao_Paulo), com o token `cron-job-org-trigger-3` (válido até
> 2027-12-05). Teste de disparo retornou 204 No Content. Os tokens antigos
> (trigger e trigger-2) foram apagados — os valores deles se perderam porque
> ninguém copiou na tela de criação; o GitHub só mostra o valor uma vez.
> Lição: copiar o token na tela de criação imediatamente, antes de navegar.
>
> O token do GitHub é criado por você, nunca vai no chat, no código nem no
> repositório. Ele fica guardado só no cron-job.org.

## Como funciona

O cron-job.org chama a API do GitHub a cada 20 minutos. Cada chamada dispara
uma execução do workflow (gatilho `workflow_dispatch`), que roda o scraper
normalmente. O serviço é gratuito (sem plano pago, mantido por doações),
aceita POST com cabeçalhos e corpo personalizados, roda até 1x por minuto e
avisa por e-mail se a chamada falhar. Confirmado no site oficial em 2026-12-05.

## Passo 1 — criar o token no GitHub (você)

1. Abrir https://github.com/settings/tokens?type=beta (Fine-grained tokens).
2. **Generate new token**.
3. **Token name**: `cron-job-org-trigger`
4. **Expiration**: 1 ano (anote para renovar — quando expirar, o agendador
   para de funcionar e o GitHub não avisa o cron-job.org).
5. **Repository access**: **Only select repositories** → marcar
   `preco/plantar-scraper`.
6. **Repository permissions** → **Actions** → **Read and write**.
   (É a única permissão necessária; Metadata: Read entra automaticamente.)
7. **Generate token** e copiar o valor na hora — o GitHub só mostra uma vez.
   Começa com `github_pat_...`.

## Passo 2 — criar a conta no cron-job.org (você)

1. Abrir https://cron-job.org e clicar em **Sign up** (e-mail + senha, grátis).
2. Confirmar o e-mail, se pedir, e entrar.

## Passo 3 — criar o job (valores exatos)

Dashboard → **Create cronjob**:

| Campo | Valor |
|---|---|
| **Title** | `Scraper Plantar Agronomia — trigger` |
| **URL** | `https://api.github.com/repos/preco/plantar-scraper/actions/workflows/scrape.yml/dispatches` |
| **Schedule** | expressão cron `7,27,47 * * * *` (a cada 20 min, mesmos minutos do cron do GitHub; o fuso pode ser UTC ou America/Sao_Paulo — os minutos são iguais nos dois) |
| **Request method** (aba Advanced) | `POST` |
| **Request body** | `{"ref":"main"}` |

**Headers** (aba Advanced, adicionar um por linha):

| Header | Valor |
|---|---|
| `Authorization` | `Bearer COLE_O_TOKEN_AQUI` (o token do Passo 1) |
| `Accept` | `application/vnd.github+json` |
| `X-GitHub-Api-Version` | `2022-11-28` |
| `Content-Type` | `application/json` |

Ativar **failure notifications** para o seu e-mail (o cron-job.org avisa se
uma chamada falhar).

## Passo 4 — testar

1. No cron-job.org, usar **Run now** / **Test run** no job.
2. Em até ~30 segundos deve aparecer uma execução nova em
   https://github.com/preco/plantar-scraper/actions com gatilho
   `workflow_dispatch`.
3. No histórico do job no cron-job.org, o sucesso é **HTTP 204**
   (o GitHub devolve 204 vazio nessa versão da API).
4. Se der **401**: o token está errado ou expirado — gerar outro no Passo 1.
   Se der **404**: conferir a URL (o endpoint só aceita POST; GET também dá 404).

## Segurança e manutenção

- O token só tem acesso a **um** repositório e só pode ler/escrever Actions.
  Ele não lê código, não lê secrets e não mexe no banco.
- Para revogar: https://github.com/settings/tokens → apagar
  `cron-job-org-trigger`. O agendador para na hora.
- O token expira em 1 ano: renovar e trocar no cron-job.org antes do
  vencimento, senão as execuções param silenciosamente (o cron-job.org
  avisa por e-mail nas falhas).
- Não commitar o token em lugar nenhum. Ele vive só no cron-job.org.
