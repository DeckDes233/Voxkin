function transitionIdentity(identity, event, nextSessionId) {
  if (event === 'respawn_packet') {
    return { sessionId: identity.sessionId, revision: identity.revision };
  }
  if (!['initial_spawn', 'death', 'disconnect'].includes(event)) {
    throw new Error(`未知 Bridge lifecycle event: ${event}`);
  }
  if (!nextSessionId) throw new Error(`Bridge lifecycle event ${event} 缺少新 session_id`);
  return { sessionId: String(nextSessionId), revision: 0 };
}

export function installBridgeSessionLifecycle({
  bot,
  client,
  getIdentity,
  setIdentity,
  createSessionId,
  isDeathPending,
  onDeath = () => {},
  onRespawn,
}) {
  const advance = (event) => {
    const previous = { ...getIdentity() };
    const identity = transitionIdentity(previous, event, createSessionId());
    setIdentity(identity);
    if (event === 'death') onDeath(previous);
    return identity;
  };

  const handleRespawnPacket = (packet) => {
    const deathRespawn = Boolean(isDeathPending());
    const identity = transitionIdentity(getIdentity(), 'respawn_packet');
    setIdentity(identity);
    onRespawn({ packet, deathRespawn, identity });
  };
  const handleSpawn = () => advance('initial_spawn');
  const handleDeath = () => advance('death');
  bot.once('spawn', handleSpawn);
  bot.on('death', handleDeath);
  bot.once('end', () => {
    bot.removeListener('spawn', handleSpawn);
    bot.removeListener('death', handleDeath);
    client.removeListener('respawn', handleRespawnPacket);
    advance('disconnect');
  });
  client.on('respawn', handleRespawnPacket);

  return { handleRespawnPacket, advance };
}
