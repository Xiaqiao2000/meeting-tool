import nacl from 'tweetnacl'

export interface LoginChallenge {
  challenge: string
  public_key: string
}

function base64(bytes: Uint8Array): string {
  return btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''))
}

export function encryptMessage(plaintext: string, issued: LoginChallenge) {
  const serverKey = Uint8Array.from(atob(issued.public_key), char => char.charCodeAt(0))
  const client = nacl.box.keyPair()
  const nonce = nacl.randomBytes(nacl.box.nonceLength)
  const ciphertext = nacl.box(new TextEncoder().encode(plaintext), nonce, serverKey, client.secretKey)
  const message = new Uint8Array(nonce.length + ciphertext.length)
  message.set(nonce)
  message.set(ciphertext, nonce.length)
  return {
    challenge: issued.challenge,
    client_key: base64(client.publicKey),
    ciphertext: base64(message)
  }
}

export function encryptPassword(password: string, issued: LoginChallenge) {
  const { ciphertext, ...envelope } = encryptMessage(password, issued)
  return { ...envelope, encrypted_password: ciphertext }
}
