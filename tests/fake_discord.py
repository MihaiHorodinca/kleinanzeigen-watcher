"""A Discord server and people tapping on their phones, without a network."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import discord
from discord import ui

SERVER = 123456789012345678


def http_error(status: int, text: str = "no") -> discord.HTTPException:
    kind = {403: discord.Forbidden, 404: discord.NotFound}.get(
        status, discord.DiscordServerError if status >= 500 else discord.HTTPException)
    return kind(SimpleNamespace(status=status, reason=text), text)


def checked(view: ui.View | ui.LayoutView | None):
    """The limits Discord enforces."""
    if view is None:
        return None
    payload = view.to_components()
    assert payload, "Discord rejects a view without buttons"
    seen: list[str] = []

    def walk(c: dict) -> int:
        if c["type"] == 2:
            assert len(c.get("label") or "") <= 80 and len(c.get("url") or "") <= 512
        if c["type"] == 3:
            assert 1 <= len(c["options"]) <= 25 and len(c.get("placeholder") or "") <= 150
            assert all(1 <= len(o["label"]) <= 100 for o in c["options"])
            assert len({o["value"] for o in c["options"]}) == len(c["options"])
        if "custom_id" in c:
            assert len(c["custom_id"]) <= 100
            seen.append(c["custom_id"])
        return 1 + sum(walk(x) for x in [*c.get("components", []), *([c["accessory"]] if c.get("accessory") else [])])
    count = sum(walk(c) for c in payload)
    assert len(seen) == len(set(seen))
    if isinstance(view, ui.LayoutView):
        assert count <= 40 and view.content_length() <= 4000
    else:
        assert len(payload) <= 5
    return view


def text_of(view: ui.LayoutView) -> str:
    return "\n".join(x.content for x in view.walk_children() if isinstance(x, ui.TextDisplay))


class Message:
    def __init__(self, channel, id, content, view, silent=False):
        self.channel, self.id, self.content, self.view, self.pinned = channel, id, content, view, False
        self.silent = silent

    @property
    def text(self) -> str:
        return self.content or text_of(self.view)

    async def edit(self, *, view):
        self.channel.server.trouble()
        if self not in self.channel.messages:
            raise http_error(404)
        self.view = checked(view)

    async def pin(self):
        self.pinned = True


class Channel:
    def __init__(self, server, id, name, category=None):
        self.server, self.id, self.name, self.category_id = server, id, name, category and category.id
        self.messages: list[Message] = []

    async def send(self, content=None, *, view=None, silent=False):
        self.server.trouble(view)
        assert content is None or 0 < len(content) <= 2000
        m = Message(self, self.server.next_id(), content, checked(view), silent)
        self.messages.append(m)
        return m

    def get_partial_message(self, id):
        return next((m for m in self.messages if m.id == id), None) or Message(self, id, "gone", None)

    async def edit(self, *, name=None, category=None):
        self.server.trouble()
        self.name, self.category_id = name or self.name, category.id if category else self.category_id


class Server:
    """Stands in for both the guild and the client."""

    def __init__(self):
        self.id, self.channels, self._ids = SERVER, {}, 10 ** 17
        self.fail = None  # an error, or a function of the view that returns one
        self.login_errors: list[Exception] = []
        self.joined = True
        self.bot = None

    def next_id(self) -> int:
        self._ids += 1
        return self._ids

    def trouble(self, view=None):
        if error := self.fail(view) if callable(self.fail) and not isinstance(self.fail, Exception) else self.fail:
            raise error

    # the client
    def event(self, handler):
        setattr(self, handler.__name__, handler)

    def get_guild(self, id):
        return self if self.joined and id == SERVER else None

    async def login(self, token):
        if self.login_errors:
            raise self.login_errors.pop(0)

    async def connect(self):
        await self.on_ready()
        await asyncio.Event().wait()

    async def close(self):
        pass

    # the guild
    def get_channel(self, id):
        return self.channels.get(id)

    async def _create(self, name, category=None):
        self.trouble()
        await asyncio.sleep(0)
        c = Channel(self, self.next_id(), name, category)
        self.channels[c.id] = c
        return c

    async def create_category(self, name):
        return await self._create(name)

    async def create_text_channel(self, name, *, category):
        return await self._create(name, category)

    # for the tests
    @property
    def layout(self) -> dict[str, list[str]]:
        top = {c.id: c.name for c in self.channels.values() if c.category_id is None}
        return {name: [c.name for c in self.channels.values() if c.category_id == id] for id, name in top.items()}

    def channel(self, name) -> Channel:
        [c] = [c for c in self.channels.values() if c.name == name]
        return c

    @property
    def panel(self) -> Message:
        [m] = [m for m in self.channel("control").messages if m.view]
        return m

    async def settle(self):
        while self.bot._tasks:
            await asyncio.gather(*self.bot._tasks)


class Tap:
    """One interaction. Discord accepts exactly one first answer to it."""

    def __init__(self, phone, message, data=None):
        self.phone, self.message, self.data = phone, message, data
        self.type, self.guild_id, self.user = discord.InteractionType.component, SERVER, SimpleNamespace(id=phone.user)
        self.response = self.followup = self
        self.done = False

    def is_done(self):
        return self.done

    def _answer(self):
        assert not self.done, "answered twice"
        self.done = True

    async def send_message(self, text, *, ephemeral, view=None):
        self._answer()
        self._show(text, view, ephemeral)

    async def send(self, text, *, ephemeral, view=None):
        assert self.done
        self._show(text, view, ephemeral)

    def _show(self, text, view, ephemeral=True):
        assert ephemeral and 0 < len(text) <= 2000
        self.phone.text, self.phone.view = text, checked(view)

    async def edit_message(self, *, view, content=None):
        self.phone.server.trouble(view)
        self._answer()
        if content is None:
            self.message.view = checked(view)
        else:
            assert self.message.flags.ephemeral, "only private messages have text to replace"
            self._show(content, view)

    async def edit_original_response(self, *, content, view):
        assert self.done
        self._show(content, view)

    async def send_modal(self, form):
        self._answer()
        payload = form.to_dict()
        assert len(payload["title"]) <= 45 and 1 <= len(payload["components"]) <= 5
        for label in payload["components"]:
            assert len(label["label"]) <= 45 and len(label.get("description") or "") <= 100
            field = label["component"]
            if field["type"] == 4:
                assert len(field.get("value") or "") <= field["max_length"]
        self.phone.modal = form
        self.phone.modal_message = self.message


PRIVATE = SimpleNamespace(flags=SimpleNamespace(ephemeral=True))


class Phone:
    """What one person sees: their private message, an open form, and the server."""

    def __init__(self, server: Server, user: int = 1):
        self.server, self.user = server, user
        self.text, self.view, self.modal, self.modal_message = "", None, None, None

    # ---- public messages: the bot gets only the button's ID

    async def tap(self, message: Message, custom_id: str, *values: str) -> Tap:
        message.flags = SimpleNamespace(ephemeral=False)
        i = Tap(self, message, {"custom_id": custom_id, "values": list(values)})
        await self.server.on_interaction(i)
        assert i.done, "Discord would show: this interaction failed"
        return i

    async def panel(self, label: str) -> None:
        [b] = [x for x in self.server.panel.view.walk_children() if isinstance(x, ui.Button) and x.label == label]
        await self.tap(self.server.panel, b.custom_id)

    async def open(self, search) -> None:
        if not self.server.channels:
            await self.server.on_ready()
        await self.server.bot.refresh()
        menus = [x for x in self.server.panel.view.walk_children() if isinstance(x, ui.Select)]
        [menu] = [m for m in menus if str(search.id) in [o.value for o in m.options]]
        await self.tap(self.server.panel, menu.custom_id, str(search.id))

    # ---- the private message

    def _items(self, kind) -> list:
        return [x for x in self.view.children if isinstance(x, kind)] if self.view else []

    @property
    def buttons(self) -> list[str]:
        return [b.label for b in self._items(ui.Button) if not b.url]

    @property
    def menus(self) -> list[str]:
        return [m.placeholder or m.options[0].label for m in self._items(ui.Select)]

    @property
    def chosen(self) -> list[str]:
        return [o.label for m in self._items(ui.Select) for o in m.options if o.default]

    async def _act(self, item) -> None:
        i, view = Tap(self, PRIVATE), self.view
        await view.interaction_check(i)
        await item.callback(i)
        assert i.done, "Discord would show: this interaction failed"

    async def press(self, label: str) -> None:
        [b] = [b for b in self._items(ui.Button) if b.label == label]
        await self._act(b)

    async def choose(self, menu: str, *labels: str) -> None:
        m = self._items(ui.Select)[self.menus.index(menu)]
        m._values = [next(o.value for o in m.options if o.label == label) for label in labels]
        assert m.min_values <= len(m._values) <= m.max_values
        await self._act(m)

    # ---- the open form

    @property
    def form(self) -> dict:
        out = {}
        for label in self.modal.children:
            c = label.component
            if isinstance(c, ui.TextInput):
                out[label.text] = c.default or ""
            elif isinstance(c, ui.Select):
                [out[label.text]] = [o.value for o in c.options if o.default]
            else:
                out[label.text] = {o.value for o in c.options if o.default}
        return out

    async def fill(self, fields: dict) -> None:
        """Submit the form with these changes."""
        values = self.form
        assert set(fields) <= set(values)
        for label in self.modal.children:
            c, value = label.component, (values | fields)[label.text]
            if isinstance(c, ui.TextInput):
                assert (value or not c.required) and len(value) <= c.max_length
                c._value = value
            elif isinstance(c, ui.Select):
                assert value in [o.value for o in c.options]
                c._values = [value]
            else:
                c._values = list(value)
        i, form = Tap(self, self.modal_message), self.modal
        self.modal = None
        await form.on_submit(i)
        assert i.done
