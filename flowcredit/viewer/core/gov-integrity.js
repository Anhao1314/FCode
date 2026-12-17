/* A link check is not kernel verification. Shared UI projection only. */
export function integrityState(chain) {
  const verification=chain?.verification||"none";
  const count=Array.isArray(chain?.events)?chain.events.length:0;
  if(chain?.chain_intact===false && (count||chain.tamper))return {text:"链断裂",tone:"bad",count};
  if(verification==="link-only")return {text:"仅链接校验 · 完整性未确认",tone:"dim",count};
  if(verification==="kernel" && chain?.chain_intact===true && count>0)return {text:"链完整",tone:"ok",count};
  return {text:"完整性未确认",tone:"dim",count};
}
