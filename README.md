# Fila Virtual UnB — inscrição automática

Vigia https://imoveisunb.unb.br/fila-virtual/ e envia o formulário de inscrição **no segundo em que ele abre**
(os formulários da SPI abrem em horário marcado, hoje sempre segunda 15h de Brasília). Avisa no celular pelo app **ntfy**.

## Instalar (10 min)
1. Crie um repositório **público** no GitHub e suba estes arquivos (público = minutos do Actions ilimitados; os dados ficam nos Secrets, que não aparecem).
2. *Settings → Secrets and variables → Actions → Secrets*: `NOME`, `SOBRENOME`, `CPF`, `EMAIL`, `DDD`, `TELEFONE`, `NTFY_TOPICO` (um nome difícil, ex. `fila-unb-camila-8f3k2`).
3. Aba *Variables*:
   - `MODO` = `simular` no começo (só avisa o que enviaria). Depois de conferir, troque para `enviar`.
   - `EXCLUIR` = imóveis que ela não quer, separados por vírgula (ex. `sqn-214-bl-i-ap-608,sqn-212-bl-i-ap-406`).
   - `ALVOS` (opcional) = regex dos imóveis aceitos; padrão `^(sqn|sqnw|sqsw|ccsw)-`.
4. A Camila instala o app ntfy e assina o mesmo tópico.
5. *Actions → fila-unb → Run workflow* para começar já.

## Avisos que chegam
- `Imóvel na mira` — achou um imóvel novo e vai inscrever quando abrir.
- `✅ Inscrita` — enviou.
- `❌ Falhou` — tocar abre o formulário: preencher à mão na hora.

`enviados.json` guarda os imóveis já tratados (para não inscrever duas vezes). Para reinscrever um, apague a linha dele.
Teste local: `python3 fila_unb_auto.py --teste`.
