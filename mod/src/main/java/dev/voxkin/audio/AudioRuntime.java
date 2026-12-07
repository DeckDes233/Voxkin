package dev.voxkin.audio;

import dev.voxkin.audio.mixin.SoundManagerAccessor;
import dev.voxkin.audio.mixin.SoundSystemAccessor;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.network.AbstractClientPlayerEntity;
import net.minecraft.client.sound.Channel;
import net.minecraft.client.sound.SoundEngine;
import net.minecraft.client.sound.SoundSystem;
import net.minecraft.client.sound.Source;
import net.minecraft.client.world.ClientWorld;
import net.minecraft.sound.SoundCategory;
import net.minecraft.util.math.Vec3d;

import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;

public final class AudioRuntime {
    private static final String BOT_NAME = System.getProperty("voxkin.audio.bot", "Voxkin");
    private static volatile PcmStream stream = new PcmStream();

    // 以下状态只由 Minecraft 客户端线程更新，Source 本身只由声音线程操作。
    private static ClientWorld world;
    private static PcmStream activeStream;
    private static CompletableFuture<Channel.SourceManager> source;
    private static Vec3d position = Vec3d.ZERO;
    private static final AtomicBoolean UPDATE_QUEUED = new AtomicBoolean();

    private AudioRuntime() {}

    public static synchronized void enqueue(byte[] data, Runnable onConsume) {
        if (stream.isClosed()) {
            stream = new PcmStream();
        }
        stream.offer(data, onConsume);
    }

    public static synchronized void requestFlush() {
        // 旧声源只持有旧流。清空旧流和安装新流不依赖下一个客户端 tick。
        PcmStream previous = stream;
        stream = new PcmStream();
        previous.close();
    }

    public static void tick(MinecraftClient client) {
        if (world != client.world) {
            if (world != null) {
                requestFlush();
            }
            world = client.world;
            position = Vec3d.ZERO;
        }
        PcmStream latest = stream;
        if (activeStream != latest || latest.isClosed() || world == null) {
            stopSource();
            activeStream = latest;
        }
        if (world == null) {
            return;
        }
        if (source == null && !latest.hasData()) {
            return;
        }

        for (AbstractClientPlayerEntity player : world.getPlayers()) {
            if (player.getName().getString().equals(BOT_NAME)) {
                position = player.getPos().add(0.0, 1.6, 0.0);
                break;
            }
        }
        Vec3d soundPosition = position;
        float volume = client.options.getSoundVolume(SoundCategory.VOICE);

        if (source == null) {
            openSource(client, latest, soundPosition, volume);
            return;
        }
        if (!source.isDone()) {
            return;
        }
        if (source.isCompletedExceptionally() || source.getNow(null) == null) {
            source = null;
            return;
        }
        Channel.SourceManager manager = source.getNow(null);
        if (UPDATE_QUEUED.compareAndSet(false, true)) {
            manager.run(created -> {
                if (!latest.isClosed()) {
                    created.setPosition(soundPosition);
                    created.setVolume(volume);
                }
            });
            soundChannel(client).execute(ignored -> UPDATE_QUEUED.set(false));
        }
    }

    private static Channel soundChannel(MinecraftClient client) {
        SoundSystem system = ((SoundManagerAccessor) client.getSoundManager()).getSoundSystem();
        return ((SoundSystemAccessor) system).getChannel();
    }

    private static void openSource(MinecraftClient client, PcmStream audio, Vec3d position, float volume) {
        source = soundChannel(client).createSource(SoundEngine.RunMode.STREAMING);
        source.thenAccept(manager -> {
            if (manager != null) {
                manager.run(created -> {
                    if (audio.isClosed()) {
                        created.stop();
                        return;
                    }
                    created.setRelative(false);
                    created.setAttenuation(1.0f);
                    created.setVolume(volume);
                    created.setPosition(position);
                    created.setStream(audio);
                    if (!audio.isClosed()) {
                        created.play();
                    }
                });
            }
        });
    }

    private static void stopSource() {
        if (source != null) {
            UPDATE_QUEUED.set(false);
            source.thenAccept(manager -> {
                if (manager != null) {
                    manager.run(Source::stop);
                }
            });
            // Channel 的声音线程停止后会释放声源和 OpenAL 缓冲区。
            source = null;
        }
    }

    public static void shutdown() {
        requestFlush();
        stopSource();
    }
}
