# Bot Apostas Pro

Bot Discord em Python para servidor de apostas, com painéis profissionais, respostas automáticas, avisos diários e segurança anti-spam.

## Instalar

```bash
pip install -r requirements.txt
```

Coloque o token no arquivo `.env`:

```env
DISCORD_TOKEN=seu_token_aqui
```

Depois rode:

```bash
python main.py
```

## Comandos principais

- `/dono` define o cargo dono do bot.
- `/iabot` configura respostas automáticas por palavras-chave.
- `/configbot` configura avisos diários.
- `/seguranca` abre o painel de segurança.
- `/statusbot` mostra o status geral.
- `/ajuda` mostra a central de comandos.

## Observações

O bot salva as configurações em `bot_apostas.sqlite3`.
As mensagens de painel são privadas para quem usa o comando.

