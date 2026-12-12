# Validação do Splitter 0.9.17

12 de dezembro de 2026 · Blender 5.2.0 LTS · Windows

## Resultado

As 101 suítes padrão passaram. O registro inicial inclui 622 testes de unittest, dos quais 19 dependiam de modelos externos e foram pulados. Há também suítes com verificações próprias. Na 0.9.16, 82 de 99 suítes passavam. Parte da mudança vem da atualização de expectativas antigas sobre nomes das peças, idioma, alinhamento da vista, ordem do painel e recusa de encaixes pelo cortador sólido. Foram acrescentadas duas suítes para Plano e baixo-relevo.

Os 19 testes foram executados nas rodadas complementares. O consolidado de 101 suítes registra 622 testes de unittest, sem falhas ou pulos. As placas foram reimportadas dos GLB locais para recuperar os materiais originais. Na placa Osso, a importação renumerou os vértices. Foi usado um contorno equivalente de 21 vértices, com a mesma face-semente 1414 e profundidade de 5 mm. A numeração antiga não pôde ser reproduzida. Para a segunda pata do Gato, a referência de 485 faces foi recuperada da Peça 004 e conferida contra as mesmas faces do modelo original após a mudança de escala.

No modelo do Gato reduzido por um fator de 11,725, o encaixe de 8 × 12 mm da segunda pata ultrapassa a margem de 0,4 mm e é recusado nas duas versões. O mesmo teste com 8 × 12 mm passou na escala original. Na versão reduzida, a contraprova com pinos de 4 × 6 mm passou nas duas patas.

A bateria ampliada comparou os 840 identificadores anteriores e adicionou 186 verificações. Todos os 771 casos aprovados da 0.9.16 passaram novamente. Os 54 apontamentos anteriores ficaram distribuídos entre 45 aprovações e nove recusas por limites geométricos. Foram conferidas as assinaturas SHA-256 dos arquivos reais nos casos comparáveis.

| Grupo | Total | Aprovados | Recusas previstas no roteiro | Recusas confirmadas | Entradas inválidas |
|---|---:|---:|---:|---:|---:|
| Plano e encaixes | 378 | 377 | 1 | 0 | 0 |
| Contorno, Material e Sólido | 182 | 171 | 2 | 9 | 0 |
| STL e OBJ locais | 124 | 112 | 0 | 0 | 12 |
| Montagem | 72 | 72 | 0 | 0 | 0 |
| Cápsulas e primitivas | 84 | 84 | 0 | 0 | 0 |
| Oito modelos adicionais | 168 | 168 | 0 | 0 | 0 |
| Contraprovas dos limites | 18 | 9 | 9 | 0 | 0 |
| **Total** | **1.026** | **993** | **12** | **9** | **12** |

As contraprovas repetem intencionalmente configurações do grupo Contorno para verificar a mensagem de recusa, a integridade da origem e a ausência de peças parciais. Os 1.026 registros representam execuções, com esses controles incluídos.

- Em seis casos do modelo inclinado, a profundidade pedida de 5 mm ultrapassava os 2,60 mm disponíveis. As mesmas rotas e folgas passaram com 1,5 mm.
- Em três casos a folga de 0,25 mm consumiria todo o baixo-relevo de 0,25 mm. As três rotas passaram com 0,10 mm. A bateria histórica mantém os nove registros como falha bruta. O executor atualizado exige a rejeição com a mensagem específica.
- As 12 entradas inválidas usam o mesmo STL do Gato. Antes do corte havia dez arestas abertas e uma ligada a três faces. Em uma cópia em memória, removemos uma face excedente e fechamos as aberturas. Os 12 testes adicionais passaram. O STL original e as cenas fornecidas permanecem intactos. Essas contraprovas estão fora das 1.026 execuções.

## Três cenas de diagnóstico

A instalação em perfil temporário reabriu o corte confirmado com cápsula e gerou as três prévias. Nenhuma preferência da instalação de uso diário foi alterada.

| Entrada | Causa verificada | Resultado |
|---|---|---|
| Placa Chest, plano a 37% | O acabamento tentava contar um conjunto de contornos inexistente. | A reconstrução inválida é descartada e as peças ficam fechadas. |
| Elipsoide, eixo 2, folga de 0,12 mm | O acabamento criava duas faces degeneradas depois do corte. | O candidato passa por validação antes de substituir a tampa. A malha válida foi mantida. |
| Contorno plano, Extrudar, folga zero | A medição antiga usava outra diagonal para faces empenadas. | A superfície visível tem 60.788,845 mm³. As partes somam 60.788,844 mm³. |

A diferença de 158,736 mm³ no contorno era um erro de medição. Ao conferir novamente o ZIP da 0.9.16, a medição pela triangulação visível eliminou 15 falsos alarmes de contorno e revelou outros 15 problemas em Plano. No Plano, as faces empenadas atravessadas pelo corte agora são divididas pelas diagonais da superfície visível. O cálculo da área de contato usa a cobertura dos triângulos na triangulação restrita, evitando classificar os triângulos por um centro comparado com uma borda que já se deslocou.

Nos 143 cortes sem encaixe e sem folga com medição de volume, o maior desvio relativo absoluto foi 0,000145%, abaixo do critério de 0,005% com piso absoluto de 0,03 mm³. No corte por profundidade, quando os dois solucionadores falham com uma borda coincidente, uma terceira tentativa afasta os dois perfis em 0,0002 mm na mesma direção para conservar a folga relativa.

## Encaixes e montagem

Em 520 casos, foram medidos 592 pinos nas malhas finais, sendo 296 cilíndricos e 296 em cápsula. Os testes variaram a peça macho, o posicionamento central, linear, em grade ou manual, a orientação e o chanfro. No Cavalete e no QR, a busca automática pôde alinhar as cápsulas à borda estreita. Uma regressão detectada na grade de quatro cápsulas foi corrigida verificando as extremidades durante a escolha do espaçamento.

| Medição | Amostras | Maior erro ou interseção | Limite |
|---|---:|---:|---:|
| Folga lateral de 0 a 0,30 mm por lado | 21.312 | 0,0000101 mm | 0,006 mm |
| Folga no fundo de 0 a 0,55 mm | 592 | 0,00000595 mm | 0,006 mm |
| Interseção na montagem linear | 360 | 0,0002502 mm³ | 0,005 mm³ |

O maior resíduo de interseção subiu em relação aos 0,000056 mm³ medidos na 0.9.16. Ele ocorreu no modelo lobulado completamente montado com folga zero entre as peças e ficou em cerca de 5% do limite. A validação é digital. Não foram feitos fatiamento, impressão ou ensaio de força de inserção.

## Reprodução

Use o ZIP instalável, o Blender 5.2 e a pasta local dos modelos. O grupo real depende dos nomes definidos em `bateria.py`. Os modelos do usuário ficam fora do repositório.

```powershell
./evidence/0.9.17/executar.ps1 -Pacote ./dist/chest_part_splitter-0.9.17.zip -Modelos $modelos -Destino $pastaNova
```

O grupo extra gera trevo, onda de sete lobos, vaso, prisma pentagonal torcido, flor de oito pétalas, hélice, concha e coroa. A verificação de volume usa [Mesh.loop_triangles do Blender](https://docs.blender.org/api/current/bpy.types.Mesh.html#bpy.types.Mesh.loop_triangles). A [documentação de processamento de malhas do CGAL](https://doc.cgal.org/latest/Polygon_mesh_processing/index.html) serviu de referência para separar as verificações de topologia, degeneração e volume. A extensão continua usando as bibliotecas do Blender.

SHA-256 do ZIP `0F21BC6F1D36BB39D95188F6F3F900966F6E9C0A740A3F28CC6DDF96ECDBC007`.
