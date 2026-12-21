"""Session lifecycle races without launching a CLI or calling a model."""
import asyncio

from brains import ClaudeBrain, ClaudeSession


async def test_clear_during_warmup_disconnects_the_connecting_client():
    entered, ready = asyncio.Event(), asyncio.Event()
    events = []

    class Client:
        async def disconnect(self):
            events.append('disconnected')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)

    async def connect(resume):
        session.client = Client()
        entered.set()
        await ready.wait()
        events.append('connected')

    session._connect = connect
    warm = asyncio.create_task(session.warm())
    await entered.wait()
    close = asyncio.create_task(session.close())
    await asyncio.sleep(0)
    assert not close.done()
    ready.set()
    await asyncio.gather(warm, close)
    assert events == ['connected', 'disconnected']
    assert session.client is None


async def test_model_too_new_for_claude_code_falls_back_to_the_default():
    from claude_agent_sdk import ResultMessage

    error = "API Error: 400 Claude Code 2.1.238 does not support this model; version 2.1.280 or newer is required."
    models, shown = [], []

    class Client:
        def __init__(self):
            self.model = 'claude-new'

        async def set_model(self, model):
            self.model = model

        async def query(self, prompt):
            models.append(self.model)

        async def receive_messages(self):
            text = error if self.model == 'claude-new' else 'hi'
            yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=1, session_id='s', result=text)

    session = ClaudeSession(ClaudeBrain(lambda: 'claude-new'), '.', '', None)
    session.client, session.model = Client(), 'claude-new'

    async def on_text(text):
        shown.append(text)

    assert await session.ask('hello', on_text) == 'hi'
    assert shown == ['hi']  # the Claude Code error never reaches the chat
    assert models == ['claude-new', None]
    # The next message goes straight to the default instead of failing first.
    assert await session.ask('again', on_text) == 'hi'
    assert models == ['claude-new', None, None]


async def test_a_dead_claude_code_is_started_again_once_before_it_did_anything():
    from claude_agent_sdk import CLIConnectionError, ResultMessage

    connects, shown = [], []

    class Dead:
        async def query(self, prompt):
            raise CLIConnectionError("Cannot write to terminated process (exit code: 143)")

        async def disconnect(self):
            pass

    class Alive(Dead):
        async def query(self, prompt):
            pass

        async def receive_messages(self):
            yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=1, session_id='s', result='posted')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client = Dead()

    async def connect(resume):
        connects.append(resume)
        session.client = Alive()
    session._connect = connect

    async def on_text(text):
        shown.append(text)

    assert await session.ask('post it', on_text) == 'posted' and shown == ['posted'] and connects == [None]


async def test_no_second_try_once_claude_code_started_working():
    import pytest
    from claude_agent_sdk import AssistantMessage, ProcessError, TextBlock

    class DiesMidway:
        async def query(self, prompt):
            pass

        async def receive_messages(self):
            yield AssistantMessage(content=[TextBlock(text='Posting now')], model='m')
            raise ProcessError("Command failed", exit_code=143)

        async def disconnect(self):
            pass

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client = DiesMidway()
    session.stderr.append("fatal: killed")

    async def connect(resume):
        raise AssertionError("must not start again: the post may already be out")
    session._connect = connect

    async def on_text(text):
        pass

    with pytest.raises(ProcessError):
        await session.ask('post it', on_text)


def test_ken_ignores_this_computers_own_claude_code_setup():
    import claude_agent_sdk

    seen = {}

    class Client:
        def __init__(self, options):
            seen['options'] = options

        async def connect(self):
            pass

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    real = claude_agent_sdk.ClaudeSDKClient
    claude_agent_sdk.ClaudeSDKClient = Client
    try:
        asyncio.run(session._connect(None))
    finally:
        claude_agent_sdk.ClaudeSDKClient = real
    o = seen['options']
    assert o.setting_sources == [] and o.strict_mcp_config and o.max_buffer_size >= 32 * 1024 * 1024
    assert o.stderr is not None


async def test_session_is_saved_before_completion_and_error_results_fail():
    import pytest
    from claude_agent_sdk import ResultMessage, SystemMessage
    class Client:
        async def query(self, prompt):
            pass
        async def receive_messages(self):
            yield SystemMessage(subtype='init', data={'session_id': 'early-session'})
            assert session.session_id == 'early-session'
            yield ResultMessage(subtype='error_max_turns', duration_ms=1, duration_api_ms=1,
                                is_error=True, num_turns=1, session_id='early-session', result='Turn limit reached')
    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client = Client()
    async def text(value):
        raise AssertionError('An error is not a successful result')
    with pytest.raises(RuntimeError, match='Turn limit'):
        await session.ask('work', text)
    assert session.session_id == 'early-session'


async def test_a_message_sent_as_the_turn_ends_gets_its_own_answer_in_the_same_reply():
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, UserMessage

    def done(text):
        return ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False,
                             num_turns=1, session_id='s', result=text)

    class Client:
        async def query(self, prompt):
            pass

        async def receive_messages(self):
            yield UserMessage(content='first')
            assert await session.steer('second')  # they write while Ken is still on the first
            yield AssistantMessage(content=[TextBlock(text='one')], model='m')
            yield done('one')
            yield UserMessage(content='second')  # Claude Code takes it in as a turn of its own
            yield AssistantMessage(content=[TextBlock(text='two')], model='m')
            yield done('two')
            raise AssertionError('read past the answer to their last message')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client, session.model = Client(), ''
    said = []

    async def on_text(text):
        said.append(text)

    await session.ask('first', on_text)
    assert said == ['one', 'two'] and not session.busy
    assert not await session.steer('late')  # nothing running: it waits for its own turn


async def test_claude_codes_own_api_error_line_is_not_a_reply():
    """A refused request (e.g. a plan's included AI used up) comes as an AssistantMessage marked with an error, then a
    failed result: Ken says it once, in its own words, instead of showing the raw "API Error: 402 …" as a reply."""
    import pytest
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

    class Client:
        async def query(self, prompt):
            pass

        async def receive_messages(self):
            yield AssistantMessage(content=[TextBlock(text='API Error: 402 Out of included AI')], model='m', error='billing_error')
            yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                                session_id='s', result='API Error: 402 Out of included AI')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client, session.model = Client(), ''
    said = []

    async def on_text(text):
        said.append(text)

    with pytest.raises(RuntimeError, match='402'):
        await session.ask('hi', on_text)
    assert said == []


async def test_a_message_sent_mid_reply_says_when_it_is_read_and_send_now_keeps_it():
    """Screens mark a message sent mid-reply Queued until Claude Code takes it in (it echoes each one it takes).
    Send now interrupts the step that's running without the Stop mark, so the message is read and answered."""
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, UserMessage

    def done(text):
        return ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False,
                             num_turns=1, session_id='s', result=text)

    read, interrupts = [], []

    class Client:
        async def query(self, prompt):
            pass

        async def interrupt(self):
            interrupts.append(session._stopping)

        async def receive_messages(self):
            yield UserMessage(content='first')
            assert not await session.read_now()  # nothing waits yet
            assert await session.steer('second', lambda: read.append('second'))
            assert not read
            assert await session.read_now()  # Send now
            yield done('')  # the step it was on ends
            yield UserMessage(content='second')  # and Claude Code takes their message in
            assert read == ['second']
            yield AssistantMessage(content=[TextBlock(text='two')], model='m')
            yield done('two')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client, session.model = Client(), ''
    said = []

    async def on_text(text):
        said.append(text)

    await session.ask('first', on_text)
    assert said == ['two'] and interrupts == [False]  # interrupted once, not as a Stop: the message was answered


async def test_a_message_still_waiting_when_the_turn_ends_stops_being_queued():
    from claude_agent_sdk import ResultMessage, UserMessage
    read = []

    class Client:
        async def query(self, prompt):
            pass

        async def interrupt(self):
            pass

        async def receive_messages(self):
            yield UserMessage(content='first')
            assert await session.steer('second', lambda: read.append('second'))
            await session.interrupt()  # they press Stop
            yield UserMessage(content='second')  # taken in after the stop: it starts no new work
            yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=1, session_id='s', result='')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client, session.model = Client(), ''

    async def on_text(text):
        pass

    await session.ask('first', on_text)
    assert read == ['second'] and not session._waiting and not session._taken


async def test_a_step_shows_when_the_ai_starts_it_not_after_it_wrote_all_of_it():
    """Ken writing a drawing takes ~30 seconds before the step is whole: the person sees "Drawing it for you" from the
    first words of it, and only once."""
    from claude_agent_sdk import AssistantMessage, ResultMessage, ToolUseBlock
    from claude_agent_sdk.types import StreamEvent
    seen = []

    class Client:
        async def query(self, prompt):
            pass

        async def receive_messages(self):
            ev = lambda e: StreamEvent(uuid='u', session_id='s', event=e, parent_tool_use_id=None)
            yield ev({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'tool_use', 'id': 't', 'name': 'Write', 'input': {}}})
            yield ev({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{"file_path": "/w/orn'}})
            assert seen == []  # not yet: half a name says nothing
            yield ev({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': 'ament.html", "content": "<p>'}})
            assert seen == ['Drawing it for you']  # before the page is written
            yield AssistantMessage(content=[ToolUseBlock(id='t', name='Write', input={'file_path': '/w/ornament.html', 'content': '<p>hi</p>'})], model='m')
            yield ResultMessage(subtype='success', duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id='s', result='Done')

    session = ClaudeSession(ClaudeBrain(), '.', '', None)
    session.client, session.model = Client(), ''

    async def on_text(text):
        pass

    async def on_tool(line):
        seen.append(line)

    await session.ask('show me', on_text, on_tool=on_tool)
    assert seen == ['Drawing it for you']
