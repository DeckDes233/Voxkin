import assert from 'node:assert/strict';
import test from 'node:test';
import protocol from 'minecraft-protocol';
import { applyProtocol767ItemFormat } from '../protocol_767.js';

test('1.21.1 inventory keeps the slot after a potion in sync', () => {
  applyProtocol767ItemFormat();
  const options = { state: 'play', version: '1.21.1' };
  // 两格正常库存：一瓶基础药水、三颗钻石，光标为空。字节独立于待测编码器。
  const packet = Buffer.from('13 00 01 02 01 e6 07 01 00 1f 01 00 00 00 03 a5 06 00 00 00'.replaceAll(' ', ''), 'hex');
  const { data, metadata } = protocol.createDeserializer(options).parsePacketBuffer(packet);
  assert.equal(metadata.size, packet.length);
  assert.equal(data.name, 'window_items');
  assert.equal(data.params.items[0].components[0].type, 'potion_contents');
  assert.equal(data.params.items[1].itemId, 805);
  assert.equal(data.params.items[1].itemCount, 3);
  assert.deepEqual(protocol.createSerializer({ ...options, isServer: true }).createPacketBuffer(data), packet);
});

test('1.21.1 inline trim material keeps its model index and registry key without consuming later slots', () => {
  applyProtocol767ItemFormat();
  applyProtocol767ItemFormat();
  const options = {state: 'play', version: '1.21.1'};
  // 协议 767：直接纹饰材质、引用纹饰图案、相邻三颗钻石和空光标。
  // 材质字段按 Paper DIRECT_STREAM_CODEC 独立拼出：名称、原料 VarInt、f32、注册表键→UTF8、NBT 描述。
  const packet = Buffer.from(('13 00 01 02 01 e6 07 01 00 23 00 03 74 65 73 05 3f 19 99 9a ' +
    '01 04 04 64 61 72 6b 08 00 04 54 72 69 6d 06 01 03 a5 06 00 00 00').replaceAll(' ', ''), 'hex');
  const {data, metadata} = protocol.createDeserializer(options).parsePacketBuffer(packet);
  const trim = data.params.items[0].components[0];
  assert.equal(trim.type, 'trim');
  assert.ok(Math.abs(trim.data.material.data.itemModelIndex - 0.6) < 1e-6);
  assert.deepEqual(trim.data.material.data.overrideArmorAssets, [{key: 4, value: 'dark'}]);
  assert.equal(trim.data.material.data.description.value, 'Trim');
  assert.deepEqual(trim.data.pattern, {patternId: 5});
  assert.equal(data.params.items[1].itemCount, 3);
  assert.equal(data.params.items[1].itemId, 805);
  assert.equal(metadata.size, packet.length);
  const serializer = protocol.createSerializer({...options, isServer: true});
  assert.deepEqual(serializer.createPacketBuffer(data), packet);
  // 用非零初值验证编码器确实写入直接材质的 VarInt 0。
  const written = Buffer.alloc(packet.length, 0xff);
  assert.equal(serializer.proto.write(data, written, 0, serializer.mainType), packet.length);
  assert.deepEqual(written, packet);
  assert.throws(() => protocol.createDeserializer(options).parsePacketBuffer(packet.subarray(0, 34)), /PartialRead|read|buffer/i);
});

test('1.21 and 1.21.1 share protocol 767 and preserve registry-backed trim IDs', () => {
  applyProtocol767ItemFormat();
  const packet = Buffer.from('13 00 01 01 01 e6 07 01 00 23 05 06 01 00'.replaceAll(' ', ''), 'hex');
  for (const version of ['1.21', '1.21.1']) {
    const options = {state: 'play', version};
    const {data, metadata} = protocol.createDeserializer(options).parsePacketBuffer(packet);
    assert.deepEqual(data.params.items[0].components[0].data, {
      material: {materialId: 4}, pattern: {patternId: 5}, showInTooltip: true,
    });
    assert.equal(metadata.size, packet.length);
    assert.deepEqual(protocol.createSerializer({...options, isServer: true}).createPacketBuffer(data), packet);
  }
});

test('767 matches Paper recipe IDs and decodes adjacent recipes without drifting', () => {
  applyProtocol767ItemFormat();
  const options = {state: 'play', version: '1.21.1'};
  // 对应 Paper 1.21.1 原生 RecipeHolder 编码的两条配方。名称长度、类型 ID 和负载分别列出。
  const packet = Buffer.concat([
    Buffer.from('77 02 22'.replaceAll(' ', ''), 'hex'), Buffer.from('minecraft:yellow_glazed_terracotta'),
    Buffer.from('0f 00 01 01 01 af 03 00 00 01 9f 04 00 00 3d cc cc cd c8 01 39'.replaceAll(' ', ''), 'hex'),
    Buffer.from('minecraft:wild_armor_trim_smithing_template_smithing_trim'),
    Buffer.from('15 01 01 f9 09 00 00 00 00'.replaceAll(' ', ''), 'hex'),
  ]);
  const {data, metadata} = protocol.createDeserializer(options).parsePacketBuffer(packet);
  assert.equal(metadata.size, packet.length);
  const [smelting, trim] = data.params.recipes;
  assert.equal(smelting.type, 'minecraft:smelting');
  assert.equal(smelting.data.result.itemId, 543);
  assert.equal(smelting.data.cookTime, 200);
  assert.equal(trim.type, 'minecraft:smithing_trim');
  assert.equal(trim.data.template[0].itemId, 1273);
  assert.deepEqual(protocol.createSerializer({...options, isServer: true}).createPacketBuffer(data), packet);
});

test('767 reads optional block-property ranges and NBT before the next inventory slot', () => {
  applyProtocol767ItemFormat();
  const options = {state: 'play', version: '1.21.1'};
  const packet = Buffer.from(('13 00 01 02 01 e6 07 01 00 0a 02 ' +
    '00 01 02 03 61 67 65 00 00 01 01 37 04 6f 70 65 6e 01 04 74 72 75 65 01 0a 00 ' +
    '00 00 00 01 03 a5 06 00 00 00').replaceAll(' ', ''), 'hex');
  const {data, metadata} = protocol.createDeserializer(options).parsePacketBuffer(packet);
  const [bounded, absent] = data.params.items[0].components[0].data.predicates;
  assert.deepEqual(bounded.properties[0].value, {minValue: undefined, maxValue: '7'});
  assert.deepEqual(bounded.properties[1].value, {exactValue: 'true'});
  assert.equal(bounded.nbt.type, 'compound');
  assert.equal(absent.nbt, undefined);
  assert.equal(data.params.items[1].itemCount, 3);
  assert.equal(metadata.size, packet.length);
  assert.deepEqual(protocol.createSerializer({...options, isServer: true}).createPacketBuffer(data), packet);
});
