"""Telegram can't draw a Markdown table, so Ken's tables reach it as plain lines."""
import bot


def test_two_columns_become_one_line_each():
    said = "Prices today:\n\n| Plan | Price |\n|---|---|\n| Basic | $10 |\n| Pro | $25 |\n\nPick one."
    assert bot.for_telegram(said) == "Prices today:\n\n• Basic: $10\n• Pro: $25\n\nPick one."


def test_more_columns_name_each_value():
    said = ("| Flight | Leaves | Price |\n"
            "| :--- | :---: | ---: |\n"
            "| TAP 1 | 09:10 | €80 |\n"
            "| **Ryanair 2** | | €35 |")
    assert bot.for_telegram(said) == "**TAP 1**\nLeaves: 09:10\nPrice: €80\n\n**Ryanair 2**\nPrice: €35"
    sent = bot.md_to_html(bot.for_telegram(said))
    assert "|" not in sent and "---" not in sent
    assert "<b>TAP 1</b>" in sent and "<b>Ryanair 2</b>" in sent


def test_a_pipe_in_a_cell_and_no_outer_pipes():
    said = "Name | Means\n--- | ---\na \\| b | either one"
    assert bot.for_telegram(said) == "• a | b: either one"


def test_what_is_not_a_table_stays():
    code = "```\n| a | b |\n|---|---|\n| 1 | 2 |\n```"
    assert bot.for_telegram(code) == code
    for plain in ("Run `ls | wc -l` now", "a | b\nno rule under it", "One line\n---\nAnother"):
        assert bot.for_telegram(plain) == plain


async def test_a_reply_with_a_table_is_sent_as_lines():
    sent = []

    class Bot:
        async def send_message(self, chat, text, **kw):
            sent.append(text)

    old = bot.ALLOWED_USER_ID
    bot.ALLOWED_USER_ID = 7
    try:
        await bot.send_outbound(Bot(), "| Job | State |\n|---|---|\n| Brief | done |")
    finally:
        bot.ALLOWED_USER_ID = old
    assert sent == ["• Brief: done"]
