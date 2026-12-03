import minecraftData from 'minecraft-data';

export function applyProtocol767ItemFormat() {
  const protocol = minecraftData('1.21.1').protocol;
  const types = protocol.types;
  // 1.21.1 的 PotionContents 到效果列表为止。额外读取 1.21.2 的名称会吃掉下一格的字节。
  const schema = types.SlotComponent;
  const data = schema[1].find(field => field.name === 'data');
  const fields = data.type[1].fields.potion_contents[1];
  if (fields.at(-1)?.name === 'customName') fields.pop();

  // Paper 1.21.1 的 TrimMaterial.DIRECT_STREAM_CODEC 在原料 ID 后写 f32，覆盖表的键为注册表 VarInt。
  const trim = types.ArmorTrimMaterial[1];
  const overrides = trim.find(field => field.name === 'overrideArmorAssets');
  if (overrides) {
    const key = overrides.type[1].type[1].find(field => field.name === 'key');
    if (key.type === 'string') key.type = 'varint';
    if (!trim.some(field => field.name === 'itemModelIndex')) {
      trim.splice(trim.indexOf(overrides), 0, {name: 'itemModelIndex', type: 'f32'});
    }
  }

  // 1.21.1 BlockPredicate 对 NBT 和范围两端分别使用带一字节存在标志的 optional。
  const predicateNbt = types.ItemBlockPredicate[1].find(field => field.name === 'nbt');
  if (predicateNbt?.type === 'anonOptionalNbt') predicateNbt.type = ['option', 'anonymousNbt'];
  const propertyValue = types.ItemBlockProperty[1].find(field => field.name === 'value');
  const range = propertyValue.type[1].fields.false[1];
  for (const bound of range) {
    if (bound.type === 'string') bound.type = ['option', 'string'];
  }

  // 767 的实际 RECIPE_SERIALIZER 没有 crafting_special_banneraddpattern；旧条目错移后续配方 ID。
  const recipes = protocol.play.toClient.types.packet_declare_recipes[1][0].type[1].type[1];
  const serializers = recipes.find(field => field.name === 'type').type[1];
  if (serializers.mappings['11'] === 'minecraft:crafting_special_banneraddpattern') {
    serializers.mappings = Object.fromEntries(Object.entries(serializers.mappings)
      .filter(([id]) => Number(id) !== 11)
      .map(([id, name]) => [Number(id) > 11 ? Number(id) - 1 : Number(id), name]));
  }
}
