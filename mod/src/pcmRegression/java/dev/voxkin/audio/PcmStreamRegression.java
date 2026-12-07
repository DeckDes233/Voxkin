package dev.voxkin.audio;

import java.nio.ByteBuffer;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

public final class PcmStreamRegression {
    public static void main(String[] args) throws Exception {
        firstReadAndBounds();
        flushDuringRead();
    }

    private static void firstReadAndBounds() {
        AtomicInteger receipts = new AtomicInteger();
        try (PcmStream stream = new PcmStream()) {
            ByteBuffer idle = stream.read(64_000);
            check(idle.isDirect() && idle.remaining() == 6_400 && idle.getShort() == 0, "短静音");
            check(stream.offer(new byte[]{1, 2, 3, 4}, receipts::incrementAndGet), "入队");
            check(receipts.get() == 0, "入队不能取得消费回执");
            ByteBuffer first = stream.read(2);
            check(first.isDirect() && first.get() == 1 && first.get() == 2, "第一批 PCM");
            ByteBuffer last = stream.read(2);
            check(last.get() == 3 && last.get() == 4 && receipts.get() == 1, "分段读入只回执一次");
            check(stream.offer(new byte[512_000], () -> {}), "容量足够的大分块");
            check(!stream.offer(new byte[256_000], () -> {}), "满缓冲拒绝整个分块");
            check(!stream.offer(new byte[1], () -> {}), "拒绝不对齐采样");
        }
    }

    private static void flushDuringRead() throws Exception {
        try (PcmStream old = new PcmStream(); PcmStream next = new PcmStream()) {
            CountDownLatch reading = new CountDownLatch(1);
            CountDownLatch release = new CountDownLatch(1);
            AtomicInteger received = new AtomicInteger();
            old.offer(new byte[]{1, 2}, () -> {
                reading.countDown();
                await(release);
            });
            old.offer(new byte[]{3, 4}, received::incrementAndGet);
            try (var executor = Executors.newSingleThreadExecutor()) {
                var readingFirst = executor.submit(() -> old.read(2));
                try {
                    await(reading);
                    old.close();
                    check(next.offer(new byte[]{5, 6}, received::incrementAndGet), "接受刷新后的新 PCM");
                    check(!old.hasData() && old.read(2) == null, "刷新使旧流结束");
                    check(!old.offer(new byte[]{7, 8}, received::incrementAndGet), "拒绝写入已失效流");
                    ByteBuffer output = next.read(2);
                    check(output.get() == 5 && output.get() == 6 && received.get() == 1, "只读入新 PCM");
                } finally {
                    release.countDown();
                }
                check(readingFirst.get(2, TimeUnit.SECONDS).remaining() == 2, "已开始的读仍可返回");
            }
        }
        System.out.println("PcmStreamRegression: 2 checks passed");
    }

    private static void await(CountDownLatch latch) {
        try {
            check(latch.await(2, TimeUnit.SECONDS), "等待测试事件");
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            throw new AssertionError(error);
        }
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }
}
