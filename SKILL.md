---
name: lovable-prompt-builder
description: >
  Use when the user wants an end-to-end, gated Lovable workflow for planning,
  building, redesigning, repairing, testing, or releasing a website, web app or native mobile app (beta),
  including landing pages, portfolios, experiential sites, dashboards, internal
  tools, and SaaS; classify the project mode, turn source material into persistent
  knowledge, sequence Plan and Build work, and avoid forcing unnecessary stack,
  while excluding one-off Lovable questions that do not involve project work.
license: MIT
---

# Lovable Prompt Builder

Skill para conduzir projetos no Lovable da intenção ao release, com processo
proporcional ao tipo de produto. O fluxo completo está em
`references/vibecode-core.md`; as capacidades atuais do Lovable e o formato dos
prompts estão em `references/platform-lovable.md`.

## Origin version check

Uma vez por conversa, no início de um uso relevante, rode `python3 scripts/skill_update.py check`
(só leitura, com cache de 24h). Se houver versão nova, resuma as mudanças, diga o impacto e
ofereça a atualização. Aplique só depois do "sim". Sem Python ou rede, siga com a cópia local.
Never self-update silently. Origem: https://github.com/AndreAlmeidaDC/lovable-prompt-builder. Detalhes em
`references/version-check.md`.

## Quando usar

Use esta skill quando o trabalho envolver Lovable para:

- criar ou redesenhar landing pages, sites institucionais, portfólios e experiências
  interativas;
- construir aplicações web, SaaS, dashboards e ferramentas internas;
- criar app nativo de iPhone e Android, recurso em beta no Lovable;
- estruturar um projeto novo ou recuperar um projeto que perdeu direção;
- transformar briefing, arquivos, URLs, screenshots e decisões existentes em
  especificação executável;
- revisar segurança, acessibilidade, qualidade, performance e preparação para
  publicação.

Não presuma que todo projeto precisa de autenticação, banco, Supabase, analytics,
email ou pagamento. Classifique o projeto primeiro.

## Arquivos que devem ser carregados

1. Sempre carregue `references/vibecode-core.md`.
2. Sempre carregue `references/platform-lovable.md`.
3. Para landing pages, portfólios, campanhas ou sites com ambição visual, carregue
   `references/experience-sites.md`.
4. Para qualquer interface pública ou usada por terceiros, carregue
   `references/accessibility-web.md`.
5. Quando houver dados, autenticação, integrações, pagamentos ou publicação,
   carregue `security-checklist.md`.
6. Quando houver dúvida sobre o tipo de projeto, carregue
   `references/archetypes.md`.

## Contrato de execução

- Use primeiro o contexto que o usuário já forneceu. Não repita perguntas respondidas.
- Diferencie fatos verificados, decisão do usuário, alegação de terceiros e inferência.
- Separe conhecimento persistente, plano, ação atual e verificação.
- Em integração direta com o Lovable, use as ferramentas disponíveis; sem integração,
  entregue prompts para a ponte manual.
- Implemente uma unidade verificável por vez. Não acumule mudanças não testadas.
- Não publique, envie dados reais, acione checkout ou altere serviços externos sem
  autorização explícita.
- Gate técnico não substitui aprovação humana de marca, conteúdo ou experiência.

## Histórico

Versão 2026.12.26. Mudanças em `CHANGELOG.md`.
