package dev.voxkin.audio;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.WebSocket;
import java.nio.ByteBuffer;
import java.time.Duration;
import java.util.ArrayDeque;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.CountDownLatch;

public final class AudioSocketClient {
    private static final int MAX_CONTROL_CHARS = 4_096;
    private static final int MAX_ACKS = 128;
    private final URI uri;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    private volatile boolean running = true;
    private volatile Listener connection;
    private Thread thread;

    private record Header(String turnId, long sequence, long generation) {}

    public AudioSocketClient(String url) {
        this.uri = URI.create(url);
    }

    public void start() {
        thread = new Thread(this::loop, "voxkin-audio-socket");
        thread.setDaemon(true);
        thread.start();
    }

    private void loop() {
        while (running) {
            Listener current = new Listener();
            connection = current;
            try {
                if (!running) {
                    break;
                }
                http.newWebSocketBuilder().connectTimeout(Duration.ofSeconds(5)).buildAsync(uri, current).get();
                System.out.println("[voxkin-audio] 已连接 " + uri);
                current.closed.await();
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                break;
            } catch (Exception error) {
                if (running) {
                    System.out.println("[voxkin-audio] 连接失败: " + error.getMessage());
                }
            } finally {
                current.terminate();
                connection = null;
            }
            if (running) {
                try {
                    Thread.sleep(3000);
                } catch (InterruptedException error) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        }
    }

    public void stop() {
        running = false;
        Listener current = connection;
        if (current != null) {
            current.terminate();
        }
        thread.interrupt();
        http.shutdownNow();
    }

    private final class Listener implements WebSocket.Listener {
        private final CountDownLatch closed = new CountDownLatch(1);
        private final StringBuilder text = new StringBuilder();
        private final ArrayDeque<String> acknowledgements = new ArrayDeque<>();
        private WebSocket socket;
        private boolean terminated;
        private boolean writingAck;
        private Long generation;
        private Header pending;
        private ByteBuffer payload;

        @Override
        public synchronized void onOpen(WebSocket webSocket) {
            if (terminated) {
                webSocket.abort();
                return;
            }
            socket = webSocket;
            webSocket.request(1);
        }

        @Override
        public synchronized CompletionStage<?> onText(WebSocket webSocket, CharSequence data, boolean last) {
            if (terminated) {
                return null;
            }
            try {
                if (data.length() > MAX_CONTROL_CHARS - text.length()) {
                    throw new IllegalArgumentException("音频控制帧过长");
                }
                text.append(data);
                if (last) {
                    handleText(text.toString());
                    text.setLength(0);
                }
                webSocket.request(1);
            } catch (RuntimeException error) {
                protocolError(error.getMessage());
            }
            return null;
        }

        private void handleText(String message) {
            if (message.equals("pong")) {
                return;
            }
            JsonObject object = JsonParser.parseString(message).getAsJsonObject();
            String type = object.get("type").getAsString();
            switch (type) {
                case "welcome" -> validateFormat(object);
                case "pcm" -> {
                    validateFormat(object);
                    int bytes = object.get("bytes").getAsInt();
                    long packetGeneration = object.has("generation") ? object.get("generation").getAsLong()
                            : generation == null ? 0 : generation;
                    if (pending != null || bytes <= 0 || bytes > PcmStream.MAX_PACKET_BYTES || (bytes & 1) != 0
                            || (generation != null && packetGeneration != generation)) {
                        throw new IllegalArgumentException("PCM 帧头不合规");
                    }
                    generation = packetGeneration;
                    pending = new Header(object.get("turn_id").getAsString(), object.get("seq").getAsLong(),
                            packetGeneration);
                    payload = ByteBuffer.allocate(bytes);
                }
                case "flush" -> {
                    long nextGeneration = object.has("generation") ? object.get("generation").getAsLong()
                            : generation == null ? 0 : generation + 1;
                    if (generation != null && nextGeneration <= generation) {
                        return;
                    }
                    pending = null;
                    payload = null;
                    generation = nextGeneration;
                    acknowledgements.clear();
                    AudioRuntime.requestFlush();
                }
                default -> {}
            }
        }

        private void validateFormat(JsonObject object) {
            if (object.get("sample_rate").getAsInt() != 32000 || object.get("channels").getAsInt() != 1
                    || !object.get("format").getAsString().equals("s16le")) {
                throw new IllegalArgumentException("不支持 PCM 音频格式");
            }
        }

        @Override
        public synchronized CompletionStage<?> onBinary(WebSocket webSocket, ByteBuffer data, boolean last) {
            if (terminated) {
                return null;
            }
            if (pending == null || data.remaining() > payload.remaining()) {
                protocolError("PCM 分块与帧头不匹配");
                return null;
            }
            payload.put(data);
            if (last) {
                if (payload.hasRemaining()) {
                    protocolError("PCM 分块缺少字节");
                    return null;
                }
                Header header = pending;
                byte[] pcm = payload.array();
                pending = null;
                payload = null;
                acknowledge("pcm_received", header);
                if (!terminated) {
                    AudioRuntime.enqueue(pcm, () -> acknowledge("pcm_consumed", header));
                }
            }
            webSocket.request(1);
            return null;
        }

        private synchronized void acknowledge(String type, Header header) {
            if (terminated || generation == null || header.generation() != generation) {
                return;
            }
            if (acknowledgements.size() >= MAX_ACKS) {
                protocolError("音频回执积压");
                return;
            }
            JsonObject event = new JsonObject();
            event.addProperty("type", type);
            event.addProperty("turn_id", header.turnId());
            event.addProperty("seq", header.sequence());
            event.addProperty("generation", header.generation());
            acknowledgements.addLast(event.toString());
            sendNextAck();
        }

        private synchronized void sendNextAck() {
            if (terminated || writingAck || acknowledgements.isEmpty()) {
                return;
            }
            writingAck = true;
            socket.sendText(acknowledgements.removeFirst(), true).whenCompleteAsync((webSocket, error) -> {
                synchronized (this) {
                    writingAck = false;
                    if (error != null) {
                        terminate();
                    } else {
                        sendNextAck();
                    }
                }
            });
        }

        @Override
        public CompletionStage<?> onClose(WebSocket webSocket, int statusCode, String reason) {
            terminate();
            return null;
        }

        @Override
        public void onError(WebSocket webSocket, Throwable error) {
            System.out.println("[voxkin-audio] 连接错误: " + error.getMessage());
            terminate();
        }

        private void protocolError(String reason) {
            System.out.println("[voxkin-audio] " + reason);
            terminate();
        }

        private synchronized void terminate() {
            if (terminated) {
                return;
            }
            terminated = true;
            pending = null;
            payload = null;
            acknowledgements.clear();
            if (socket != null) {
                socket.abort();
            }
            AudioRuntime.requestFlush();
            closed.countDown();
        }
    }
}
