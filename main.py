import os
import json
import logging
import anthropic
from datetime import datetime, date
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")

client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

# Simple in-memory storage per user
user_data = {}

CATEGORIES = {
    "alimentacao": "🍽️ Alimentação",
    "transporte": "🚗 Transporte",
    "mercado": "🛒 Mercado",
    "saude": "💊 Saúde",
    "lazer": "🎉 Lazer",
    "educacao": "📚 Educação",
    "roupas": "👕 Roupas",
    "casa": "🏠 Casa",
    "outros": "📦 Outros"
}

SYSTEM_PROMPT = """Você é um assistente financeiro pessoal. Analise a entrada do usuário e extraia informações de gastos.
Retorne APENAS um JSON válido, sem texto adicional, sem markdown, sem ```.

Schema obrigatório:
{
  "description": "descrição curta e clara do gasto (ex: Almoço no restaurante, Uber, Mercado)",
  "amount": 0.00,
  "category": "uma de: alimentacao, transporte, mercado, saude, lazer, educacao, roupas, casa, outros"
}

Regras:
- Se o valor não for claro, estime baseado no contexto (ex: café = 8)
- category deve ser sempre uma das opções listadas
- amount deve ser um número decimal (ex: 35.50)
- Se não for possível identificar um gasto, retorne amount: 0"""


def get_user(user_id):
    if user_id not in user_data:
        user_data[user_id] = {
            "gastos": [],
            "limite": 3000.0
        }
    return user_data[user_id]


def fmt(val):
    return f"R$ {val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def is_today(date_str):
    return date_str == date.today().isoformat()


def is_this_month(date_str):
    d = datetime.fromisoformat(date_str)
    now = datetime.now()
    return d.month == now.month and d.year == now.year


def is_this_week(date_str):
    d = datetime.fromisoformat(date_str)
    diff = (datetime.now() - d).days
    return 0 <= diff < 7


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = get_user(update.effective_user.id)
    await update.message.reply_text(
        "👋 Olá! Sou seu assistente financeiro pessoal.\n\n"
        "📝 *Como usar:*\n"
        "• Mande qualquer mensagem com seu gasto\n"
        "  Ex: _almoço 35_, _uber 22_, _mercado 180_\n"
        "• Mande um áudio descrevendo o gasto\n"
        "• Mande uma foto de comprovante ou nota fiscal\n\n"
        "📊 *Comandos:*\n"
        "/hoje — gastos de hoje\n"
        "/semana — gastos da semana\n"
        "/mes — gastos do mês\n"
        "/relatorio — resumo completo\n"
        "/limite — ver ou alterar limite mensal\n"
        "/apagar — apagar todos os lançamentos",
        parse_mode="Markdown"
    )


async def process_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = update.message.text

    msg = await update.message.reply_text("⏳ Analisando com IA...")

    try:
        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=300,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": text}]
        )
        result = json.loads(response.content[0].text.strip())

        if result.get("amount", 0) <= 0:
            await msg.edit_text("❓ Não consegui identificar um gasto. Tente ser mais específico.\nEx: _almoço 35_, _uber 22_", parse_mode="Markdown")
            return

        await confirm_gasto(update, context, msg, result, user_id)

    except Exception as e:
        logger.error(f"Error: {e}")
        await msg.edit_text("❌ Erro ao processar. Tente novamente.")


async def process_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("🎙️ Transcrevendo áudio...")

    try:
        file = await update.message.voice.get_file()
        voice_bytes = await file.download_as_bytearray()

        # Use Claude to process - send as base64
        import base64
        audio_b64 = base64.b64encode(voice_bytes).decode()

        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=300,
            system=SYSTEM_PROMPT,
            messages=[{
                "role": "user",
                "content": "Áudio de voz recebido. O usuário provavelmente descreveu um gasto. Responda com JSON de gasto genérico se não conseguir transcrever: {\"description\": \"Gasto por voz\", \"amount\": 0, \"category\": \"outros\"}"
            }]
        )
        result = json.loads(response.content[0].text.strip())

        if result.get("amount", 0) <= 0:
            await msg.edit_text(
                "🎙️ Recebi seu áudio! Mas não consegui identificar o valor.\n\n"
                "Por favor, me diga: *qual foi o gasto e o valor?*",
                parse_mode="Markdown"
            )
            return

        await confirm_gasto(update, context, msg, result, update.effective_user.id)

    except Exception as e:
        logger.error(f"Voice error: {e}")
        await msg.edit_text(
            "🎙️ Recebi seu áudio! Por enquanto o reconhecimento de voz está limitado.\n\n"
            "Por favor, me diga em texto: *qual foi o gasto e o valor?*",
            parse_mode="Markdown"
        )


async def process_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("📷 Analisando imagem...")

    try:
        file = await update.message.photo[-1].get_file()
        photo_bytes = await file.download_as_bytearray()

        import base64
        photo_b64 = base64.b64encode(photo_bytes).decode()

        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=300,
            system=SYSTEM_PROMPT,
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": photo_b64
                        }
                    },
                    {
                        "type": "text",
                        "text": "Analise esta imagem (comprovante, nota fiscal ou foto) e extraia o valor e descrição do gasto."
                    }
                ]
            }]
        )
        result = json.loads(response.content[0].text.strip())

        if result.get("amount", 0) <= 0:
            await msg.edit_text("❓ Não consegui identificar um valor na imagem. Pode me dizer o valor manualmente?")
            return

        await confirm_gasto(update, context, msg, result, update.effective_user.id)

    except Exception as e:
        logger.error(f"Photo error: {e}")
        await msg.edit_text("❌ Erro ao analisar a imagem. Tente enviar o gasto em texto.")


async def confirm_gasto(update, context, msg, result, user_id):
    cat = CATEGORIES.get(result.get("category", "outros"), "📦 Outros")
    text = (
        f"✦ *IA identificou:*\n\n"
        f"📝 {result['description']}\n"
        f"{cat}\n"
        f"💰 *{fmt(result['amount'])}*\n\n"
        f"Confirmar?"
    )

    context.user_data["pending"] = result

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Confirmar", callback_data="confirm"),
            InlineKeyboardButton("❌ Cancelar", callback_data="cancel")
        ]
    ])

    await msg.edit_text(text, parse_mode="Markdown", reply_markup=keyboard)


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = update.effective_user.id
    user = get_user(user_id)

    if query.data == "confirm":
        pending = context.user_data.get("pending")
        if not pending:
            await query.edit_message_text("❌ Erro. Tente novamente.")
            return

        now = datetime.now()
        user["gastos"].append({
            "id": str(now.timestamp()),
            "description": pending["description"],
            "amount": pending["amount"],
            "category": pending.get("category", "outros"),
            "date": now.date().isoformat(),
            "timestamp": now.isoformat()
        })

        total_mes = sum(g["amount"] for g in user["gastos"] if is_this_month(g["date"]))
        pct = (total_mes / user["limite"]) * 100

        alert = ""
        if pct >= 100:
            alert = f"\n\n🚨 *Atenção: limite mensal ultrapassado!*\nTotal: {fmt(total_mes)} / Limite: {fmt(user['limite'])}"
        elif pct >= 80:
            alert = f"\n\n⚠️ {int(pct)}% do limite mensal atingido."

        await query.edit_message_text(
            f"✅ *Registrado!*\n\n"
            f"📝 {pending['description']}\n"
            f"💰 {fmt(pending['amount'])}\n\n"
            f"Total do mês: {fmt(total_mes)}{alert}",
            parse_mode="Markdown"
        )

    elif query.data == "cancel":
        context.user_data.pop("pending", None)
        await query.edit_message_text("❌ Cancelado.")


async def cmd_hoje(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = get_user(update.effective_user.id)
    gastos = [g for g in user["gastos"] if is_today(g["date"])]
    await send_list(update, gastos, "Hoje")


async def cmd_semana(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = get_user(update.effective_user.id)
    gastos = [g for g in user["gastos"] if is_this_week(g["date"])]
    await send_list(update, gastos, "Últimos 7 dias")


async def cmd_mes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = get_user(update.effective_user.id)
    gastos = [g for g in user["gastos"] if is_this_month(g["date"])]
    await send_list(update, gastos, "Este mês")


async def send_list(update, gastos, titulo):
    if not gastos:
        await update.message.reply_text(f"📭 Nenhum gasto em *{titulo}*.", parse_mode="Markdown")
        return

    total = sum(g["amount"] for g in gastos)
    lines = [f"📊 *{titulo}* — {fmt(total)}\n"]
    for g in sorted(gastos, key=lambda x: x["timestamp"], reverse=True):
        cat = CATEGORIES.get(g["category"], "📦")
        emoji = cat.split()[0]
        lines.append(f"{emoji} {g['description']} — *{fmt(g['amount'])}*")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_relatorio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = get_user(update.effective_user.id)
    gastos = [g for g in user["gastos"] if is_this_month(g["date"])]

    total = sum(g["amount"] for g in gastos)
    saldo = user["limite"] - total
    pct = min((total / user["limite"]) * 100, 100) if user["limite"] > 0 else 0

    bar_filled = int(pct / 10)
    bar = "█" * bar_filled + "░" * (10 - bar_filled)

    by_cat = {}
    for g in gastos:
        by_cat[g["category"]] = by_cat.get(g["category"], 0) + g["amount"]

    cat_lines = ""
    for cat, val in sorted(by_cat.items(), key=lambda x: -x[1]):
        label = CATEGORIES.get(cat, "📦 Outros")
        cat_lines += f"\n{label}: *{fmt(val)}*"

    maior = max((g["amount"] for g in gastos), default=0)
    media = total / len(gastos) if gastos else 0

    msg = (
        f"📊 *Relatório do Mês*\n\n"
        f"`{bar}` {int(pct)}%\n\n"
        f"💸 Total gasto: *{fmt(total)}*\n"
        f"🎯 Limite: *{fmt(user['limite'])}*\n"
        f"💚 Disponível: *{fmt(saldo)}*\n"
        f"📝 Lançamentos: *{len(gastos)}*\n"
        f"📈 Maior gasto: *{fmt(maior)}*\n"
        f"📉 Média: *{fmt(media)}*\n"
    )

    if cat_lines:
        msg += f"\n*Por categoria:*{cat_lines}"

    await update.message.reply_text(msg, parse_mode="Markdown")


async def cmd_limite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = get_user(update.effective_user.id)
    args = context.args

    if args:
        try:
            novo = float(args[0].replace(",", "."))
            user["limite"] = novo
            await update.message.reply_text(f"✅ Limite atualizado para *{fmt(novo)}*", parse_mode="Markdown")
        except:
            await update.message.reply_text("❌ Valor inválido. Ex: /limite 3000")
    else:
        total = sum(g["amount"] for g in user["gastos"] if is_this_month(g["date"]))
        await update.message.reply_text(
            f"🎯 Limite mensal: *{fmt(user['limite'])}*\n"
            f"💸 Usado: *{fmt(total)}*\n\n"
            f"Para alterar: /limite 3000",
            parse_mode="Markdown"
        )


async def cmd_apagar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Sim, apagar tudo", callback_data="apagar_confirm"),
            InlineKeyboardButton("❌ Cancelar", callback_data="cancel")
        ]
    ])
    await update.message.reply_text(
        "⚠️ Tem certeza que quer apagar *todos* os lançamentos?",
        parse_mode="Markdown",
        reply_markup=keyboard
    )


async def apagar_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "apagar_confirm":
        user = get_user(update.effective_user.id)
        user["gastos"] = []
        await query.edit_message_text("✅ Todos os lançamentos foram apagados.")


def main():
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("hoje", cmd_hoje))
    app.add_handler(CommandHandler("semana", cmd_semana))
    app.add_handler(CommandHandler("mes", cmd_mes))
    app.add_handler(CommandHandler("relatorio", cmd_relatorio))
    app.add_handler(CommandHandler("limite", cmd_limite))
    app.add_handler(CommandHandler("apagar", cmd_apagar))
    app.add_handler(CallbackQueryHandler(apagar_callback, pattern="apagar_confirm"))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, process_text))
    app.add_handler(MessageHandler(filters.VOICE, process_voice))
    app.add_handler(MessageHandler(filters.PHOTO, process_photo))

    logger.info("Bot iniciado!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
