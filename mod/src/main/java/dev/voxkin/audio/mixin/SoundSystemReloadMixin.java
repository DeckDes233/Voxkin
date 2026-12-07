package dev.voxkin.audio.mixin;

import dev.voxkin.audio.AudioRuntime;
import net.minecraft.client.sound.SoundSystem;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(SoundSystem.class)
public abstract class SoundSystemReloadMixin {
    @Inject(method = "stopAll", at = @At("HEAD"))
    private void voxkin$flushStreamingPcm(CallbackInfo callback) {
        // 设备重载会重置声音执行器，可能丢弃正在创建声源的任务。
        AudioRuntime.requestFlush();
    }
}
