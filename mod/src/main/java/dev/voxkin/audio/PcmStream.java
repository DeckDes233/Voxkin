package dev.voxkin.audio;

import net.minecraft.client.sound.AudioStream;

import javax.sound.sampled.AudioFormat;
import java.nio.ByteBuffer;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;

public final class PcmStream implements AudioStream {
    private static final AudioFormat FORMAT = new AudioFormat(32000.0f, 16, 1, true, false);
    static final int MAX_PACKET_BYTES = 512_000;
    private static final int MAX_QUEUED_BYTES = 640_000;
    private static final int MAX_QUEUED_PACKETS = 256;
    private static final int READ_BYTES = 6_400;
    private static final ByteBuffer SILENCE = ByteBuffer.allocateDirect(READ_BYTES);

    private record Packet(ByteBuffer data, Runnable onConsume) {}

    private final ArrayDeque<Packet> packets = new ArrayDeque<>();
    private int queuedBytes;
    private boolean closed;

    // 调用方移交字节数组。所有队列状态都由同一把锁保护。
    public synchronized boolean offer(byte[] data, Runnable onConsume) {
        if (closed || data.length == 0 || (data.length & 1) != 0 || data.length > MAX_PACKET_BYTES
                || data.length > MAX_QUEUED_BYTES - queuedBytes || packets.size() >= MAX_QUEUED_PACKETS) {
            return false;
        }
        packets.addLast(new Packet(ByteBuffer.wrap(data), onConsume));
        queuedBytes += data.length;
        return true;
    }

    public synchronized boolean hasData() {
        return queuedBytes > 0;
    }

    public synchronized boolean isClosed() {
        return closed;
    }

    @Override
    public AudioFormat getFormat() {
        return FORMAT;
    }

    @Override
    public ByteBuffer read(int size) {
        int limit = Math.min(size & ~1, READ_BYTES);
        if (limit <= 0) {
            return null;
        }
        ByteBuffer output;
        List<Runnable> started = new ArrayList<>();
        synchronized (this) {
            if (closed) {
                return null;
            }
            if (queuedBytes == 0) {
                // 短静音覆盖分块间隙，避免声音引擎预读数秒静音。
                return SILENCE.duplicate().limit(limit);
            }
            output = ByteBuffer.allocateDirect(Math.min(limit, queuedBytes));
            while (output.hasRemaining()) {
                Packet packet = packets.getFirst();
                ByteBuffer data = packet.data();
                if (data.position() == 0) {
                    started.add(packet.onConsume());
                }
                int copy = Math.min(output.remaining(), data.remaining());
                output.put(data.array(), data.position(), copy);
                data.position(data.position() + copy);
                queuedBytes -= copy;
                if (!data.hasRemaining()) {
                    packets.removeFirst();
                }
            }
        }
        // 声音线程读入 PCM 后才回执。回调在锁外执行，以免与 WebSocket 线程互等。
        started.forEach(Runnable::run);
        return output.flip();
    }

    @Override
    public synchronized void close() {
        closed = true;
        packets.clear();
        queuedBytes = 0;
    }
}
