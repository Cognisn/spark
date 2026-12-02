/**
 * Spark: send a chat message and stream the turn's events.
 *
 * The message travels in the body of POST /stream/chat, never in a URL: proxies and
 * firewalls refuse long URLs, and every URL log on the way would record the prompt.
 * The request goes through the page's fetch (csrf.js adds the CSRF token), and the
 * answer's text/event-stream body is read and parsed here (EventSource can only GET),
 * then dispatched to the same handlers the page has always had.
 */

let currentStream = null;
let isRequestCancelled = false;
let accumulatedContent = '';
let pendingPermissionRequestId = null;
let currentStreamId = null;

const CHAT_STREAM_PATH = '/stream/chat';

/**
 * A parser for the text/event-stream format: feed it text as it arrives, in pieces of
 * any size, and it calls onEvent(name, data) once per event. Lines end with CRLF, LF or
 * CR; a line starting with ":" is a comment; "data" lines of one event are joined with
 * a newline; a blank line ends the event; "id" and "retry" are ignored (the stream is
 * never reopened). end() delivers a last event the stream did not close with a blank line.
 */
function createEventStreamParser(onEvent) {
    let buffer = '';
    let started = false;
    let name = '';
    let data = [];

    function dispatch() {
        if (data.length) onEvent(name || 'message', data.join('\n'));
        name = '';
        data = [];
    }

    function line(text) {
        if (text === '') {
            dispatch();
            return;
        }
        if (text[0] === ':') return;
        const colon = text.indexOf(':');
        const field = colon < 0 ? text : text.slice(0, colon);
        let value = colon < 0 ? '' : text.slice(colon + 1);
        if (value[0] === ' ') value = value.slice(1);
        if (field === 'event') name = value;
        else if (field === 'data') data.push(value);
    }

    return {
        feed(text) {
            buffer += text;
            if (!started && buffer.length) {
                started = true;
                if (buffer[0] === '﻿') buffer = buffer.slice(1);
            }
            const end = /\r\n|\n|\r/g;
            let from = 0;
            let match;
            while ((match = end.exec(buffer)) !== null) {
                // A CR at the very end may be the first half of a CRLF still to come.
                if (match[0] === '\r' && match.index === buffer.length - 1) break;
                line(buffer.slice(from, match.index));
                from = match.index + match[0].length;
            }
            buffer = buffer.slice(from);
        },
        end() {
            if (buffer.endsWith('\r')) buffer = buffer.slice(0, -1);
            if (buffer) line(buffer);
            buffer = '';
            dispatch();
        },
    };
}

/**
 * Send a message and stream the response.
 */
function sendMessageWithSSE(conversationId, message, attachmentIds) {
    if (currentStream) {
        cancelCurrentRequest();
    }

    isRequestCancelled = false;
    accumulatedContent = '';

    const btn = document.getElementById('btn-send');
    btn.innerHTML = '<i class="bi bi-stop-circle" aria-hidden="true"></i>';
    btn.title = 'Stop';
    btn.setAttribute('aria-label', 'Stop the response');
    btn.onclick = cancelCurrentRequest;

    // Show the working indicator ("Thinking...") at once
    startStreamingMessage();
    chatWorking().begin();

    const body = { conversation_id: Number(conversationId), message: message };
    // Which page sends, and whether it can be seen: a held prompt counts from when it can.
    if (window.SparkPresence) {
        body.page = SparkPresence.id();
        body.visible = SparkPresence.visible();
    }
    // Files uploaded in the composer: the server names them in the message by id.
    if (attachmentIds && attachmentIds.length) body.attachments = attachmentIds.slice();

    const stream = { controller: new AbortController(), started: false };
    currentStream = stream;
    // A server-mode session is refreshed first, so the send is not answered 401.
    const ready = window.SparkSession ? window.SparkSession.ensure() : Promise.resolve(true);
    ready.then(() => {
        if (currentStream === stream) openChatStream(stream, body);
    });
}

/**
 * Post the message and read the turn's event stream.
 */
function openChatStream(stream, body) {
    const handlers = chatStreamHandlers();
    fetch(CHAT_STREAM_PATH, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(body),
        credentials: 'same-origin',
        signal: stream.controller.signal,
    }).then((response) => {
        if (currentStream !== stream) return null;
        const kind = (response.headers && response.headers.get('content-type')) || '';
        if (!response.ok || !kind.includes('text/event-stream') || !response.body) {
            return refusedBeforeStart(stream, response);
        }
        stream.started = true;
        return readEventStream(stream, response.body, (name, data) => {
            // A handler that ended the stream ends it for the rest of the chunk too.
            if (currentStream !== stream) return;
            const handler = handlers[name];
            if (handler) handler({ data: data });
        });
    }).catch(() => {
        if (currentStream !== stream) return;
        if (stream.started) {
            streamBroke();
            return;
        }
        notSent('The message did not reach Spark. Check the connection and send it again.');
    });
}

/**
 * Read a response body to its end through the parser. Stops at once when the stream is
 * closed (a cancel, the turn's end, a page change); a body that ends before the turn did
 * is a broken stream.
 */
function readEventStream(stream, body, onEvent) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    const parser = createEventStreamParser(onEvent);
    stream.reader = reader;

    function pump() {
        return reader.read().then((step) => {
            if (currentStream !== stream) return null;
            if (step.done) {
                parser.feed(decoder.decode());
                parser.end();
                if (currentStream === stream) streamBroke();
                return null;
            }
            parser.feed(decoder.decode(step.value, { stream: true }));
            if (currentStream !== stream) return null;
            return pump();
        });
    }
    return pump();
}

/**
 * The send was answered without a stream: say why, from Spark's own JSON error where
 * there is one, else name the status (a proxy or firewall in front of Spark refused it).
 */
function refusedBeforeStart(stream, response) {
    const status = response.status;
    return sparkErrorText(response).then((text) => {
        if (currentStream !== stream) return;
        notSent(text || `The request was refused before it reached Spark (HTTP ${status}).`);
    });
}

function sparkErrorText(response) {
    const kind = (response.headers && response.headers.get('content-type')) || '';
    if (!kind.includes('application/json') || typeof response.json !== 'function') {
        return Promise.resolve('');
    }
    return response.json().then((data) => {
        const text = data && (data.error || data.detail);
        return typeof text === 'string' ? text : '';
    }, () => '');
}

/** Nothing was sent: the page says why and shows the conversation as it is. */
function notSent(text) {
    closeStream();
    removeStreamingMessage();
    appendTextMessage('error', text);
    appendSystemMessage('Your message was not sent.');
    if (window.SparkSharing) SparkSharing.refresh();
}

/** The stream broke after it started: the turn runs on, and the live view picks it up. */
function streamBroke() {
    appendTextMessage('error', 'Connection lost.');
    settleStreamingMessage();
    closeStream();
    if (window.SparkSharing && SparkSharing.reattach) SparkSharing.reattach();
}

/**
 * The handlers of the turn's events, by event name, each given {data}.
 */
function chatStreamHandlers() {
    return {
        // The sender was removed from the conversation: their turn is cancelled.
        removed: () => {
            settleStreamingMessage();
            closeStream();
            if (window.SparkSharing) SparkSharing._onEvent('removed', {});
        },

        status: (e) => {
            try {
                const data = JSON.parse(e.data);
                if (data.stream_id) currentStreamId = data.stream_id;
            } catch (err) {
                // Ignore: old servers without stream_id still work.
            }
        },

        response: (e) => {
            const data = JSON.parse(e.data);
            if (data.final) {
                finaliseStreamingMessage(data.content);
                if (data.budget && window.SparkBudget) SparkBudget.show(data.budget);
                if (data.usage) {
                    updateTokenDisplay(
                        data.usage.input_tokens,
                        data.usage.output_tokens,
                        data.usage.cache_read_input_tokens,
                        data.usage.cache_creation_input_tokens
                    );
                }
            } else {
                accumulatedContent += data.content || '';
                updateStreamingMessage(accumulatedContent);
            }
        },

        // The model's reasoning: shown above the reply as it arrives, never as part of it.
        reasoning: (e) => {
            const data = JSON.parse(e.data);
            addStreamingReasoning(data.text || '');
        },

        tool_start: (e) => {
            const data = JSON.parse(e.data);
            // Finalise the current streaming bubble as a permanent message so the
            // intermediate text ("Sure! Let me check") stays visible in its own bubble.
            // Then reset for the next LLM response after tool completion.
            if (accumulatedContent.trim()) {
                finaliseStreamingMessage(accumulatedContent);
            } else {
                removeStreamingMessage();
            }
            accumulatedContent = '';
            appendStreamingToolStart(data.tool_name, data.params, data.tool_use_id);
        },

        tool_complete: (e) => {
            const data = JSON.parse(e.data);
            updateStreamingToolComplete(data.tool_use_id, data.tool_name, data.result, data.status, data.inspection,
                { signInRequired: data.signInRequired, mcpStatus: data.mcpStatus });
        },

        permission_request: (e) => {
            const data = JSON.parse(e.data);
            // chat.js queues a prompt raised while another is on screen
            if (typeof showPermissionPrompt === 'function') {
                showPermissionPrompt(data);
                return;
            }
            pendingPermissionRequestId = data.request_id;
            document.getElementById('permission-message').textContent =
                `The tool "${data.tool_name}" is requesting permission to execute.`;
            document.getElementById('permission-details').textContent =
                JSON.stringify(data.params || {}, null, 2);
            sparkShowDialog('permissionModal');
        },

        compaction_status: (e) => {
            const data = JSON.parse(e.data);
            chatWorking().compaction(data.status === 'start');
            if (data.status === 'start') {
                appendSystemMessage('Context compaction in progress...');
            } else if (data.status === 'complete') {
                appendSystemMessage(
                    `Compaction complete: ${data.original_tokens} → ${data.new_tokens} tokens ` +
                    `(${data.messages_rolled_up} messages summarised)`
                );
            }
        },

        progress: () => {
            // Tool iteration progress: could update a UI indicator
        },

        agent_model_approval: (e) => {
            const data = JSON.parse(e.data);
            showAgentModelApproval(data);
        },

        agent_start: (e) => {
            const data = JSON.parse(e.data);
            appendStreamingAgentStart(data.agent_name, data.agent_id, data.task, data.model_id);
        },

        agent_tool_call: (e) => {
            const data = JSON.parse(e.data);
            updateStreamingAgentToolCall(data.agent_id, data.tool_name, data.params);
        },

        agent_tool_result: (e) => {
            const data = JSON.parse(e.data);
            updateStreamingAgentToolResult(data.agent_id, data.tool_name, data.result, data.status, data.inspection);
        },

        agent_complete: (e) => {
            const data = JSON.parse(e.data);
            updateStreamingAgentComplete(data.agent_id, data.agent_name, data.status, data.result);
        },

        // Refused at 100% of the monthly token budget: nothing of the turn was stored.
        budget_exceeded: (e) => {
            const data = JSON.parse(e.data);
            if (window.SparkBudget) SparkBudget.show(data);
            appendTextMessage('error', data.message || 'Your monthly credits on this connection are used.');
            settleStreamingMessage();
            closeStream();
        },

        cancelled: () => {
            appendSystemMessage('Turn cancelled by user.');
        },

        complete: () => {
            finaliseStreamingToolGroup();
            settleStreamingMessage();
            closeStream();
        },

        // An error the server sent (the turn failed, or the page must be reloaded).
        error: (e) => {
            if (isRequestCancelled) return;
            let text = 'An error occurred.';
            try {
                const data = JSON.parse(e.data);
                if (data && data.message) text = data.message;
            } catch (err) {
                // Not JSON: the generic text stands.
            }
            appendTextMessage('error', text);
            settleStreamingMessage();
            closeStream();
        },
    };
}

/**
 * A turn that ends without a final reply (an error, a removal, tool results only) leaves
 * no empty bubble behind: text that arrived is kept, and the rest is removed.
 */
function settleStreamingMessage() {
    if (!streamingMessageDiv) return;
    if (accumulatedContent.trim()) finaliseStreamingMessage(accumulatedContent);
    else removeStreamingMessage();
}

/**
 * Cancel the current streaming request.
 */
function cancelCurrentRequest() {
    isRequestCancelled = true;
    // Fire-and-forget server cancel. If it fails, fall through to client-side close.
    if (currentStreamId) {
        try {
            fetch('/stream/cancel', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                // The conversation lets a replica that does not run the turn pass it on
                body: JSON.stringify({
                    stream_id: currentStreamId,
                    conversation_id: typeof conversationId !== 'undefined' ? conversationId : 0,
                }),
            }).catch(() => {});
        } catch (e) {
            // Best-effort
        }
    }
    closeStream();
    finaliseStreamingToolGroup();
    finaliseStreamingMessage(accumulatedContent || '_Request cancelled._');
}

/**
 * Check if a request is currently in progress.
 */
function isRequestInProgress() {
    return currentStream !== null;
}

/**
 * Stop reading the stream: the request and its body are aborted, so nothing is left
 * reading. The turn itself is not stopped (only Stop does that).
 */
function abortStream() {
    const stream = currentStream;
    currentStream = null;
    if (!stream) return;
    try {
        stream.controller.abort();
    } catch (e) {
        // Already aborted
    }
    if (stream.reader) {
        try {
            const cancelled = stream.reader.cancel();
            if (cancelled && typeof cancelled.catch === 'function') cancelled.catch(() => {});
        } catch (e) {
            // Already released
        }
    }
}

/**
 * Clean up the stream and reset UI.
 */
function closeStream() {
    abortStream();
    currentStreamId = null;
    accumulatedContent = '';
    // The turn is over, however it ended (finished, stopped or failed)
    chatWorking().end();

    const btn = document.getElementById('btn-send');
    if (btn) {
        btn.innerHTML = '<i class="bi bi-send" aria-hidden="true"></i>';
        btn.title = 'Send';
        btn.setAttribute('aria-label', 'Send');
        btn.onclick = null;
    }
}

// Leaving the page stops reading at once; the turn runs on, and the page that comes back
// to the conversation attaches to it.
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('pagehide', abortStream);
}
