/* Studio Connections: seal a key for one studio Mac, in the browser, so only that Mac can open it.
   Matches connections.open_sealed (studio-connections/connections.py):
     k  = RSA-OAEP-SHA256(aesKey 32 bytes + macKey 32 bytes) with the Mac's public key
     c  = AES-256-CBC(aesKey, iv, JSON plaintext)
     t  = HMAC-SHA256(macKey, iv + c)
   The plaintext names the Mac and the time, so a sealed message can't be replayed elsewhere. */
const b64=u=>{let s="";for(let i=0;i<u.length;i+=8192)s+=String.fromCharCode(...u.subarray(i,i+8192));return btoa(s);};

export async function seal(publicKeyPem, macId, name, value){
  const der=Uint8Array.from(atob(publicKeyPem.replace(/-----[^-]+-----|\s/g,"")),c=>c.charCodeAt(0));
  const pub=await crypto.subtle.importKey("spki",der,{name:"RSA-OAEP",hash:"SHA-256"},false,["encrypt"]);
  const aesRaw=crypto.getRandomValues(new Uint8Array(32)), macRaw=crypto.getRandomValues(new Uint8Array(32)), iv=crypto.getRandomValues(new Uint8Array(16));
  const aes=await crypto.subtle.importKey("raw",aesRaw,{name:"AES-CBC"},false,["encrypt"]);
  const plain=new TextEncoder().encode(JSON.stringify({name,value,mac:macId,at:Date.now()}));
  const c=new Uint8Array(await crypto.subtle.encrypt({name:"AES-CBC",iv},aes,plain));
  const keys=new Uint8Array(64);keys.set(aesRaw);keys.set(macRaw,32);
  const k=new Uint8Array(await crypto.subtle.encrypt({name:"RSA-OAEP"},pub,keys));
  const hk=await crypto.subtle.importKey("raw",macRaw,{name:"HMAC",hash:"SHA-256"},false,["sign"]);
  const ivc=new Uint8Array(16+c.length);ivc.set(iv);ivc.set(c,16);
  const t=new Uint8Array(await crypto.subtle.sign("HMAC",hk,ivc));
  return {k:b64(k),iv:b64(iv),c:b64(c),t:b64(t)};
}

export const FRAMEIO_SCOPE="openid email profile offline_access additional_info.roles";
export const IMS_AUTHORIZE="https://ims-na1.adobelogin.com/ims/authorize/v2";
/* Adobe sends the browser back here after Connect Frame.io. This exact address has to be allowed in
   the Adobe Developer Console (the Frame.io project → OAuth Web App → Redirect URI pattern). */
export const CONNECT_PAGE="https://anomalycreativeco.github.io/connect.html";

export function connectFrameio(mac){
  const n=b64(crypto.getRandomValues(new Uint8Array(18))).replace(/[+/=]/g,"");
  sessionStorage.setItem("sc_connect",JSON.stringify({n,mac:mac.id,name:mac.name,at:Date.now()}));
  const q=new URLSearchParams({client_id:mac.frameioClientId,redirect_uri:CONNECT_PAGE,scope:FRAMEIO_SCOPE,response_type:"code",state:n});
  location.href=IMS_AUTHORIZE+"?"+q;
}
