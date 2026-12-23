const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter, once } = require("node:events");
const { postAiService } = require("../src/services/aiService");

test("ingestion accepts JSON", async (t) => {
    t.mock.method(global, "fetch", async (_, options) => {
        assert.equal(options.headers.Accept, "application/json");
        return Response.json({ indexed: true });
    });
    assert.deepEqual(await postAiService("api/ingest/", {}), { indexed: true });
});

test("chat forwards chunks immediately and saves only completed answers", async (t) => {
    const saved = [];
    const path = require.resolve("../src/models/history.model");
    const previous = require.cache[path];
    require.cache[path] = { exports: {
        getSessionForUser: async () => ({ id: 1, ingestion_status: "indexed", commit_sha: "abc" }),
        getMessagesBySession: async () => [],
        createMessagePair: async (...args) => saved.push(args),
    }};
    const { chatController } = require("../src/controllers/chatController");
    t.after(() => {
        delete require.cache[require.resolve("../src/controllers/chatController")];
        if (previous) require.cache[path] = previous;
        else delete require.cache[path];
    });
    let source;
    t.mock.method(global, "fetch", async (_, options) => {
        assert.equal(options.headers.Accept, "text/event-stream");
        return new Response(new ReadableStream({ start(controller) { source = controller; } }),
            { headers: { "Content-Type": "text/event-stream" } });
    });
    const req = { body: { session_id: "s", question: "q" }, user: { id: 1 } };
    for (const complete of [false, true]) {
        const res = Object.assign(new EventEmitter(), {
            setHeader() {}, flushHeaders() { this.emit("ready"); },
            write(chunk) { this.emit("chunk", chunk); }, end() {},
        });
        const ready = once(res, "ready");
        const pending = chatController(req, res);
        await ready;
        const first = once(res, "chunk");
        const token = 'data: {"type":"token","content":"Hi"}\n\n';
        source.enqueue(Buffer.from(token.slice(0, 10)));
        source.enqueue(Buffer.from(token.slice(10)));
        assert.deepEqual(await first, [token]);
        assert.deepEqual(saved, []);
        if (complete) source.enqueue(Buffer.from('data: {"type":"done","answer":"Hi there"}\n\n'));
        source.close();
        await pending;
        assert.deepEqual(saved, complete ? [["s", "q", "Hi there"]] : []);
    }
});
