package dev.voxkin.audio;

import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientLifecycleEvents;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;

public final class VoxkinAudioClient implements ClientModInitializer {
    @Override
    public void onInitializeClient() {
        String url = System.getProperty("voxkin.audio.url", "ws://127.0.0.1:8765/ws/audio");
        AudioSocketClient client = new AudioSocketClient(url);
        client.start();
        ClientTickEvents.END_CLIENT_TICK.register(AudioRuntime::tick);
        ClientLifecycleEvents.CLIENT_STOPPING.register(minecraft -> {
            client.stop();
            AudioRuntime.shutdown();
        });
    }
}
