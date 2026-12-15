
const {
    createMessagePair,
    getSessionForUser,
    getMessagesBySession
} = require("../models/history.model");

const {
    postAiService
} = require("../services/aiService");

const chatController = async (req, res) => {
    let reader;

    try {
        const { session_id, question } = req.body;

        // Validate request
        if (
            typeof session_id !== "string" ||
            !session_id ||
            typeof question !== "string" ||
            !question.trim()
        ) {
            return res.status(400).json({
                message: "Session ID and question are required"
            });
        }

        const userId = req.user.id;

        // Verify session ownership
        const session = await getSessionForUser(
            session_id,
            userId
        );

        if (!session) {
            return res.status(403).json({
                message: "Invalid session"
            });
        }

        // Check repository ingestion
        if (
            session.ingestion_status !== "indexed" ||
            !session.commit_sha
        ) {
            return res.status(409).json({
                message: "Repository ingestion is not complete"
            });
        }

        // Get conversation history
        const previousMessages =
            typeof getMessagesBySession === "function"
                ? await getMessagesBySession(session_id)
                : [];

        const conversation_history = previousMessages
            .filter(
                (message) =>
                    message.role === "user" ||
                    message.role === "assistant"
            )
            .slice(-20)
            .map((message) => ({
                role: message.role,
                content: message.content
            }));

        // Request streaming response from AI service
        const stream = await postAiService("api/chat/", {
            session_id,
            question,
            repository_id: String(session.id),
            commit_sha: session.commit_sha,
            conversation_history
        });

        reader = stream.getReader();

        // Configure SSE response
        res.setHeader("Content-Type", "text/event-stream");
        res.setHeader("Cache-Control", "no-cache, no-transform");
        res.setHeader("Connection", "keep-alive");
        res.setHeader("X-Accel-Buffering", "no");

        res.flushHeaders();

        let buffer = "";
        let fullAnswer = "";

        // Handle client disconnection
        const handleDisconnect = () => {
            if (!res.writableEnded && reader) {
                reader.cancel().catch(() => {});
            }
        };

        res.on("close", handleDisconnect);

        try {
            const decoder = new TextDecoder();

            while (true) {
                const { done, value } = await reader.read();

                if (done) break;

                buffer += decoder.decode(value, {
                    stream: true
                });

                const events = buffer.split("\n\n");

                buffer = events.pop() || "";

                for (const event of events) {
                    const dataLine = event
                        .split("\n")
                        .find((line) => line.startsWith("data:"));

                    if (!dataLine) continue;

                    const json = dataLine.slice(5).trim();

                    let data;

                    try {
                        data = JSON.parse(json);
                    } catch {
                        continue;
                    }

                    if (data.type === "token") {
                        fullAnswer += data.content || "";
                    }

                    // Forward original SSE event to frontend
                    res.write(`data: ${json}\n\n`);
                }
            }

            // Save complete conversation after streaming
            if (fullAnswer.trim()) {
                await createMessagePair(
                    session_id,
                    question,
                    fullAnswer
                );
            }

            if (!res.writableEnded) {
                res.end();
            }

        } finally {
            res.removeListener("close", handleDisconnect);
            reader.releaseLock();
        }

    } catch (error) {
        console.error("Chat controller error:", error);

        if (reader) {
            reader.cancel().catch(() => {});
        }

        if (res.headersSent) {
            res.end();
            return;
        }

        return res.status(error.statusCode || 500).json({
            message: error.statusCode
                ? error.message
                : "Internal server error",
            code: error.code || "INTERNAL_SERVER_ERROR"
        });
    }
};

module.exports = {
    chatController
};
