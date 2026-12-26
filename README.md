# Jogo da Velha - servidor na nuvem (Render, plano grátis)

Este pacote é o mesmo jogo que roda no PC, adaptado para rodar na internet.
Com ele, o PC pode ficar desligado e os celulares acessam por um link.

## Arquivos
- server.py            -> servidor (só biblioteca padrão do Python)
- icons/               -> ícones do PWA (iPhone/Android)
- jogo-da-velha.apk    -> APK do Android servido em /app.apk
- requirements.txt     -> vazio (sem dependências)
- render.yaml          -> configuração pronta do Render

## Como publicar (passo a passo)

### 1) Subir os arquivos no GitHub
1. Crie uma conta grátis em https://github.com (se ainda não tiver).
2. Clique em "+" (canto superior direito) -> "New repository".
3. Nome: jogo-da-velha. Marque "Public". Clique em "Create repository".
4. Na página do repositório, clique em "uploading an existing file".
5. Arraste TODOS os arquivos e a pasta icons deste pacote (server.py, requirements.txt,
   render.yaml, jogo-da-velha.apk e a pasta icons).
6. Clique em "Commit changes".

### 2) Publicar no Render
1. Crie uma conta grátis em https://render.com (pode entrar com o GitHub).
2. Clique em "New +" -> "Web Service".
3. Escolha "Build and deploy from a Git repository" -> conecte o repositório jogo-da-velha.
4. Configurações (o Render pode preencher sozinho pelo render.yaml):
   - Runtime: Python
   - Build Command: pip install -r requirements.txt
   - Start Command: python server.py
   - Instance Type: Free
5. Clique em "Create Web Service" e aguarde uns minutos.
6. O Render mostra um link parecido com: https://jogo-da-velha-xxxx.onrender.com

### 3) Jogar
- No celular (Android ou iPhone, com internet): abra o link do Render.
- No iPhone: Compartilhar -> Adicionar à Tela de Início (fica com ícone de app).
- No APK Android: botão "Servidor" -> cole o link do Render.
- No PC: pode ficar desligado!

## Observações
- Plano grátis do Render: o serviço "dorme" após ~15 min sem uso; a primeira
  abertura depois disso demora uns 30-60 segundos. Depois volta ao normal.
- O placar do campeonato fica em memória (e em placar.json temporário); se o
  serviço reiniciar, o placar zera.
- O APK em /app.apk é o mesmo do PC.
