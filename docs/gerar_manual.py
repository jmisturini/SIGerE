# -*- coding: utf-8 -*-
"""Gera o Manual do Usuário do SIGerE (docs/manual-do-usuario.pdf).

Uso:
    python docs/gerar_manual.py [saida.pdf]

O conteúdo vive na lista BLOCOS, na forma (tipo, ...). Tipos aceitos:
  ('h1', texto)                    — título de seção (entra no sumário)
  ('h2', texto)                    — título de subseção (entra no sumário)
  ('p', texto)                     — parágrafo (aceita <b> e <i>)
  ('ul', [itens])                  — lista com marcadores
  ('ol', [itens])                  — passos numerados
  ('passo', texto)                 — linha em negrito ("Passo 1 — ...")
  ('table', cabecalhos, linhas, larguras, legenda)  — larguras em pontos
  ('nota' | 'atencao' | 'importante', texto)

Regenerar exige apenas Python + reportlab e as fontes Calibri do Windows
(C:\\Windows\\Fonts); nada mais é necessário. A numeração de páginas do
sumário é resolvida com multiBuild (duas passagens automáticas).
"""

import os
import sys
import importlib.util

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak,
    HRFlowable,
)
from reportlab.platypus.tableofcontents import TableOfContents

# ---------------------------------------------------------------- constantes

# Versão lida de app/version.py — a fonte única do APP_VERSION, sem duplicar
# o literal aqui (a cópia manual já divergiu uma vez: manual em 1.40.0 com o
# app em 1.41.0). O módulo é carregado direto do arquivo para não importar o
# pacote `app` — o __init__.py dele puxaria a fábrica Flask inteira, e o
# script precisa rodar standalone (python docs/gerar_manual.py).
_CAMINHO_VERSAO = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               os.pardir, 'app', 'version.py')
_spec_versao = importlib.util.spec_from_file_location('sigure_version',
                                                      _CAMINHO_VERSAO)
_modulo_versao = importlib.util.module_from_spec(_spec_versao)
_spec_versao.loader.exec_module(_modulo_versao)
VERSAO = _modulo_versao.APP_VERSION

DATA_CAPA = 'Dezembro de 2026'

PAGINA_W, PAGINA_H = A4
MARGEM = 56.0
LARGURA_UTIL = PAGINA_W - 2 * MARGEM

COR_TINTA = colors.HexColor('#1F1F1F')
COR_H1 = colors.HexColor('#33464F')      # títulos de seção, capa, cabeçalho de tabela
COR_H2 = colors.HexColor('#52798C')      # títulos de subseção
COR_CINZA = colors.HexColor('#7A7A7B')   # cabeçalho/rodapé de página, legendas
COR_BORDA_TABELA = colors.HexColor('#B5B7B7')
COR_ZEBRA = colors.HexColor('#EBEDED')
COR_MARCA_AGUA = colors.HexColor('#F2F2F3')

CALLOUTS = {
    'nota':       (colors.HexColor('#597785'), colors.HexColor('#EEF1F2')),
    'atencao':    (colors.HexColor('#A18246'), colors.HexColor('#F7F5F0')),
    'importante': (colors.HexColor('#91443D'), colors.HexColor('#F6F0EF')),
}

FONTE_DIR = r'C:\Windows\Fonts'


def _registrar_fontes():
    pdfmetrics.registerFont(TTFont('Corpo', os.path.join(FONTE_DIR, 'calibri.ttf')))
    pdfmetrics.registerFont(TTFont('Corpo-Negrito', os.path.join(FONTE_DIR, 'calibrib.ttf')))


# ------------------------------------------------------------------- estilos

def _estilos():
    s = {}
    s['h1'] = ParagraphStyle('h1', fontName='Corpo-Negrito', fontSize=19, leading=23,
                             textColor=COR_H1, spaceBefore=22, spaceAfter=4,
                             keepWithNext=1)
    s['h2'] = ParagraphStyle('h2', fontName='Corpo-Negrito', fontSize=13, leading=17,
                             textColor=COR_H2, spaceBefore=16, spaceAfter=6,
                             keepWithNext=1)
    s['p'] = ParagraphStyle('p', fontName='Corpo', fontSize=10.5, leading=15.5,
                            textColor=COR_TINTA, spaceAfter=8)
    s['ul'] = ParagraphStyle('ul', parent=s['p'], leftIndent=20, bulletIndent=7,
                             spaceAfter=3)
    s['ol'] = ParagraphStyle('ol', parent=s['p'], leftIndent=22, bulletIndent=7,
                             spaceAfter=3)
    s['passo'] = ParagraphStyle('passo', parent=s['p'], spaceBefore=6)
    s['callout'] = ParagraphStyle('callout', parent=s['p'], spaceAfter=0, fontSize=10.2)
    s['celula'] = ParagraphStyle('celula', fontName='Corpo', fontSize=9.8, leading=13,
                                 textColor=COR_TINTA)
    s['celula_n'] = ParagraphStyle('celula_n', parent=s['celula'],
                                   fontName='Corpo-Negrito')
    s['cab_tab'] = ParagraphStyle('cab_tab', fontName='Corpo-Negrito', fontSize=9.8,
                                  leading=13, textColor=colors.white, alignment=TA_CENTER)
    s['legenda'] = ParagraphStyle('legenda', fontName='Corpo', fontSize=8.5, leading=11,
                                  textColor=COR_CINZA, alignment=TA_CENTER,
                                  spaceBefore=5, spaceAfter=10)
    s['sum_titulo'] = ParagraphStyle('sum_titulo', parent=s['h1'], spaceBefore=0)
    s['toc0'] = ParagraphStyle('toc0', fontName='Corpo-Negrito', fontSize=10.8,
                               leading=15.5, textColor=COR_TINTA, spaceBefore=9)
    s['toc1'] = ParagraphStyle('toc1', fontName='Corpo', fontSize=10.2, leading=14.5,
                               textColor=COR_TINTA, leftIndent=15)
    return s


# ------------------------------------------------------- decoração de página

def _texto_espacado(canvas, x, y, texto, fonte, tamanho, espaco):
    """Desenha texto com espaçamento entre caracteres (letterspacing)."""
    t = canvas.beginText(x, y)
    t.setFont(fonte, tamanho)
    t.setCharSpace(espaco)
    t.textOut(texto)
    canvas.drawText(t)


def _capa(canvas, doc):
    canvas.saveState()
    # Marca d'água: a palavra MANUAL empilhada letra a letra na borda direita.
    canvas.setFillColor(COR_MARCA_AGUA)
    canvas.setFont('Corpo-Negrito', 205)
    y = 800
    for letra in 'MANUAL':
        canvas.drawString(447, y, letra)
        y -= 141
    # Traço decorativo, kicker, título e descrição.
    canvas.setStrokeColor(COR_H1)
    canvas.setLineWidth(3)
    canvas.line(73, 713, 110, 713)
    canvas.setFillColor(colors.HexColor('#6E7577'))
    _texto_espacado(canvas, 73, 665, 'MANUAL DO USUÁRIO · GUIA DE OPERAÇÃO',
                    'Corpo-Negrito', 11, 1.6)
    canvas.setFillColor(COR_H1)
    canvas.setFont('Corpo-Negrito', 66)
    canvas.drawString(71, 555, 'SIGerE')
    canvas.setFillColor(COR_TINTA)
    canvas.setFont('Corpo-Negrito', 15)
    texto = ('Sistema Integrado de Gerenciamento Educacional — guia completo de '
             'operação: reservas de salas, calendário, notificações, portal '
             'público, totem digital, financeiro (hora extra), RH '
             '(vale-transporte), cozinha e administração.')
    estilo = _estilos()['p']
    p = Paragraph(texto, ParagraphStyle('capa', parent=estilo, fontName='Corpo-Negrito',
                                        fontSize=15, leading=25.5, spaceAfter=0))
    _, altura = p.wrapOn(canvas, 345, 400)
    p.drawOn(canvas, 73, 480 - altura)
    # Bloco da versão com barra vertical à esquerda.
    canvas.rect(73, 160, 1.6, 125, stroke=0, fill=1)
    canvas.setFillColor(COR_TINTA)
    canvas.setFont('Corpo-Negrito', 13)
    canvas.drawString(89, 240, f'Versão do sistema v{VERSAO} · {DATA_CAPA}')
    # Rodapé da capa.
    canvas.setFillColor(colors.HexColor('#6E7577'))
    largura = pdfmetrics.stringWidth('USO INTERNO · DOCUMENTAÇÃO DE OPERAÇÃO',
                                     'Corpo-Negrito', 11) + 1.2 * 37
    _texto_espacado(canvas, (PAGINA_W - largura) / 2, 68,
                    'USO INTERNO · DOCUMENTAÇÃO DE OPERAÇÃO', 'Corpo-Negrito', 11, 1.2)
    canvas.restoreState()


def _pagina_comum(canvas, doc):
    canvas.saveState()
    # Cabeçalho.
    canvas.setFillColor(COR_CINZA)
    canvas.setFont('Corpo', 8)
    canvas.drawString(MARGEM, PAGINA_H - 40, 'SIGerE — Manual do Usuário')
    canvas.setStrokeColor(COR_H1)
    canvas.setLineWidth(1.5)
    canvas.line(MARGEM, PAGINA_H - 47, PAGINA_W - MARGEM, PAGINA_H - 47)
    # Rodapé.
    canvas.setStrokeColor(colors.HexColor('#D5DBDD'))
    canvas.setLineWidth(0.7)
    canvas.line(MARGEM, 54, PAGINA_W - MARGEM, 54)
    canvas.setFillColor(COR_CINZA)
    canvas.setFont('Corpo', 7.5)
    canvas.drawString(MARGEM, 42,
                      f'SIGerE v{VERSAO} · Sistema Integrado de Gerenciamento Educacional')
    canvas.drawRightString(PAGINA_W - MARGEM, 42, f'Página {canvas.getPageNumber() - 1}')
    canvas.restoreState()


class DocManual(SimpleDocTemplate):
    """Envia os títulos ao sumário; a capa não conta na numeração."""

    def afterFlowable(self, flowable):
        toc = getattr(flowable, '_toc', None)
        if toc:
            nivel, texto = toc
            self.notify('TOCEntry', (nivel, texto, self.page - 1, None))


# ------------------------------------------------------------- blocos → story

def _callout(tipo, texto, s):
    cor_borda, cor_fundo = CALLOUTS[tipo]
    rotulo = {'nota': 'Nota:', 'atencao': 'Atenção:', 'importante': 'Importante:'}[tipo]
    par = Paragraph(f'<font color="#{cor_borda.hexval()[2:]}"><b>{rotulo}</b></font> {texto}',
                    s['callout'])
    t = Table([[par]], colWidths=[LARGURA_UTIL])
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), cor_fundo),
        ('LINEBEFORE', (0, 0), (0, -1), 3, cor_borda),
        ('LEFTPADDING', (0, 0), (-1, -1), 12),
        ('RIGHTPADDING', (0, 0), (-1, -1), 12),
        ('TOPPADDING', (0, 0), (-1, -1), 9),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 9),
    ]))
    return [Spacer(1, 4), t, Spacer(1, 10)]


def _tabela(cabecalhos, linhas, larguras, legenda, s):
    dados = [[Paragraph(c, s['cab_tab']) for c in cabecalhos]]
    for i, linha in enumerate(linhas):
        dados.append([Paragraph(c, s['celula_n'] if j == 0 else s['celula'])
                      for j, c in enumerate(linha)])
    t = Table(dados, colWidths=larguras, repeatRows=1)
    estilo = [
        ('BACKGROUND', (0, 0), (-1, 0), COR_H1),
        ('GRID', (0, 0), (-1, -1), 0.7, COR_BORDA_TABELA),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]
    for i in range(1, len(dados)):
        if i % 2 == 0:
            estilo.append(('BACKGROUND', (0, i), (-1, i), COR_ZEBRA))
    t.setStyle(TableStyle(estilo))
    # Sem Spacer antes da tabela: o keepWithNext do título precisa prender
    # diretamente à tabela, senão o título pode ficar órfão no fim da página.
    saida = [t]
    if legenda:
        saida.append(Paragraph(legenda, s['legenda']))
    else:
        saida.append(Spacer(1, 8))
    return saida


def montar_story(blocos, s):
    story = [Spacer(1, 1), PageBreak()]
    toc = TableOfContents()
    toc.levelStyles = [s['toc0'], s['toc1']]
    toc.dotsMinLevel = 1
    story.append(Paragraph('Sumário', s['sum_titulo']))
    story.append(HRFlowable(width='100%', thickness=1.2, color=COR_H1,
                            spaceBefore=2, spaceAfter=14))
    story.append(toc)
    story.append(PageBreak())

    for bloco in blocos:
        tipo = bloco[0]
        if tipo == 'h1':
            h = Paragraph(bloco[1], s['h1'])
            h._toc = (0, bloco[1])
            story.append(h)
            hr = HRFlowable(width='100%', thickness=1.1, color=COR_H1,
                            spaceBefore=1, spaceAfter=12)
            hr.keepWithNext = 1
            story.append(hr)
        elif tipo == 'h2':
            h = Paragraph(bloco[1], s['h2'])
            h._toc = (1, bloco[1])
            story.append(h)
        elif tipo == 'p':
            story.append(Paragraph(bloco[1], s['p']))
        elif tipo == 'ul':
            for item in bloco[1]:
                story.append(Paragraph(item, s['ul'], bulletText='•'))
            story.append(Spacer(1, 5))
        elif tipo == 'ol':
            for i, item in enumerate(bloco[1], 1):
                story.append(Paragraph(item, s['ol'], bulletText=f'{i}.'))
            story.append(Spacer(1, 5))
        elif tipo == 'passo':
            story.append(Paragraph(f'<b>{bloco[1]}</b>', s['passo']))
        elif tipo == 'table':
            story.extend(_tabela(bloco[1], bloco[2], bloco[3], bloco[4], s))
        elif tipo in CALLOUTS:
            story.extend(_callout(tipo, bloco[1], s))
        else:
            raise ValueError(f'bloco desconhecido: {tipo}')
    return story


# ------------------------------------------------------------------ conteúdo

BLOCOS = [
    # ================================================================ 1
    ('h1', '1. Introdução'),
    ('h2', '1.1 Sobre o SIGerE'),
    ('p', 'O SIGerE (Sistema Integrado de Gerenciamento Educacional) é uma plataforma web '
          'para instituições de ensino que precisam gerenciar, de forma integrada, a ocupação '
          'dos espaços físicos e as rotinas administrativas da instituição. O sistema opera com '
          'múltiplas unidades educacionais: salas, reservas, cursos, feriados, usuários e os '
          'módulos de Cozinha e Financeiro são isolados por unidade, e o operador trabalha '
          'sempre sobre a unidade ativa, exibida no topo da tela.'),
    ('p', 'Os módulos do sistema são:'),
    ('ul', [
        '<b>Reservas de salas</b> — agendamento de salas de aula, auditórios, laboratórios, '
        'cozinhas e quadras, com detecção automática de conflitos, séries de repetição e '
        'aprovação administrativa;',
        '<b>Calendário</b> — consulta visual das reservas aprovadas com filtros combinados;',
        '<b>Notificações</b> — avisos no sino do sistema quando uma atividade reservada se '
        'aproxima da data (opt-in por reserva), além de avisos de mudança de status e '
        'lembretes de pendências aguardando aprovação;',
        '<b>Portal público</b> — cronograma do dia e buscas de aula, sala e professor para '
        'alunos e visitantes, sem login;',
        '<b>Totem digital</b> — painel para TVs de corredor mostrando a ocupação das salas em '
        'tempo real;',
        '<b>Financeiro</b> — lançamento de horas extras docentes para pagamento;',
        '<b>RH</b> — Vale-Transporte (pedido público do colaborador, conferência do RH e '
        'planilhas e relatório do período), Vale Alimentação e Adicional Noturno '
        '(lançamentos docentes e planilhas de pagamento);',
        '<b>Cozinha</b> — fichas técnicas operacionais (.docx), preparações com recálculo de '
        'porções e requisição de compra;',
        '<b>Administração</b> — usuários (com vínculo a uma ou mais unidades), salas, '
        'categorias, cursos, disciplinas, feriados, papéis, notificações, unidades, tokens de '
        'integração (API) e trilha de auditoria de segurança.',
    ]),
    ('h2', '1.2 Sobre este manual'),
    ('p', 'Este manual orienta o uso operacional do sistema por todos os perfis: professores, '
          'assistentes, gestores, analistas, pessoal do RH e da cozinha e administradores. Ele '
          'descreve cada tela, os campos dos formulários, as ações disponíveis, as regras de '
          'negócio e as mensagens mais comuns. A versão do sistema descrita é a '
          f'<b>{VERSAO}</b>.'),
    ('p', 'Convenções utilizadas:'),
    ('ul', [
        '<b>Negrito</b> indica nomes de botões, campos, menus e telas exatamente como aparecem '
        'no sistema;',
        '<b>Sequências numeradas</b> indicam passos na ordem em que devem ser executados;',
        'Os <b>quadros coloridos</b> destacam dicas (azul), atenção (âmbar) e pontos '
        'importantes (vermelho);',
        'As <b>listagens</b> aceitam ordenação: os cabeçalhos de tabela são clicáveis e '
        'alternam a ordem ascendente/descendente, e muitos filtros trazem a caixa '
        '<b>Ordenar por</b>;',
        'Algumas ações só aparecem para quem possui a permissão correspondente — a seção 3 '
        'explica os papéis e permissões.',
    ]),
    ('h2', '1.3 Requisitos para uso'),
    ('ul', [
        '<b>Navegador atualizado</b> (Google Chrome, Microsoft Edge ou Safari);',
        '<b>Login válido</b> criado por um administrador (o sistema não possui autocadastro);',
        '<b>Computador, tablet ou celular</b> — todas as telas se adaptam ao tamanho da tela '
        'do dispositivo.',
    ]),

    # ================================================================ 2
    ('h1', '2. Acesso ao sistema'),
    ('h2', '2.1 Entrar no sistema'),
    ('ol', [
        'Abra o navegador e acesse o endereço do SIGerE fornecido pela instituição. A página '
        'inicial pública apresenta os cartões de acesso; clique em <b>Fazer Login</b>;',
        'Digite o <b>E-mail</b> e a <b>Senha</b> cadastrados. O e-mail é o identificador de '
        'login — não existe nome de usuário;',
        'Clique em <b>Entrar</b>. Em caso de sucesso, o painel inicial é exibido com a mensagem '
        'de boas-vindas.',
    ]),
    ('atencao', 'Por segurança, o login permite no máximo <b>5 tentativas por minuto</b> por '
                'endereço IP — em redes compartilhadas, o limite é comum a todos os '
                'computadores — e, após <b>10 tentativas de senha erradas</b>, a conta é '
                'bloqueada por segurança: somente um administrador pode desbloqueá-la. '
                'Aguarde um momento entre tentativas e confira a senha antes de tentar de novo.'),
    ('h2', '2.2 Primeiro acesso e troca de senha obrigatória'),
    ('p', 'Contas recém-criadas e senhas redefinidas por um administrador chegam ao usuário em '
          'caráter temporário: o sistema <b>obriga a troca de senha</b> no primeiro login. Até a '
          'troca ser concluída, nenhuma outra tela é liberada.'),
    ('ol', [
        'Após entrar com a senha temporária, a tela de alteração de senha é apresentada;',
        'Informe a <b>Senha Atual</b>, a <b>Nova Senha</b> (mínimo de 8 caracteres, com pelo '
        'menos 1 letra maiúscula e 1 número) e a <b>Confirmação da Nova Senha</b>;',
        'Clique em <b>Atualizar Senha</b>. O sistema libera o acesso normal e confirma: “Sua '
        'senha foi atualizada com sucesso!”.',
    ]),
    ('h2', '2.3 Esqueci minha senha'),
    ('p', 'O sistema não envia e-mails de recuperação automática. Solicite ao <b>administrador</b> '
          'um <b>reset de senha</b> (seção 14.2): ele gera uma senha temporária que deve ser '
          'trocada no próximo login, conforme a seção 2.2.'),
    ('h2', '2.4 Meu Perfil'),
    ('p', 'No menu do usuário (canto superior direito, com o seu nome), acesse <b>Meu Perfil</b> '
          'para atualizar seus dados e senha:'),
    ('ul', [
        '<b>Nome Completo</b> e <b>Departamento</b> — editáveis;',
        '<b>E-mail</b> e <b>Papel</b> — somente leitura; o e-mail é o login e apenas um '
        'administrador pode alterá-lo;',
        '<b>Troca de senha</b> — opcional: informe a senha atual e a nova (mínimo de 8 '
        'caracteres, com 1 letra maiúscula e 1 número, diferente da atual).',
    ]),
    ('p', 'Clique em <b>Salvar Alterações</b> para gravar.'),
    ('h2', '2.5 Sair'),
    ('p', 'No menu do usuário, clique em <b>Sair</b>. A sessão é encerrada e o sistema retorna à '
          'tela de login. Sempre encerre a sessão ao usar um computador compartilhado.'),
    ('h2', '2.6 Conhecendo a tela principal'),
    ('p', 'Após o login, o cabeçalho superior e o menu lateral organizam todo o sistema:'),
    ('ul', [
        '<b>Menu lateral</b> — agrupado em <b>Geral</b> (Painel, Agenda), <b>Relatórios</b> '
        '(Relatório Geral e Relatório Personalizado), <b>Salas e Reservas</b> (Salas; '
        'submenu Reservas com Nova Reserva, Minhas Reservas e Todas as Reservas), '
        '<b>Financeiro</b> (Hora Extra), <b>RH</b> (Vale Transporte, Vale Alimentação e '
        'Adicional Noturno) '
        'e <b>Cozinha</b> '
        '(Ficha Técnica, Preparações, Compras). Os grupos Financeiro, RH e Cozinha só aparecem '
        'para quem tem permissão e quando o módulo está ativado na unidade;',
        '<b>Botão de contrair menu</b> — no topo da barra lateral, alterna entre o modo '
        'expandido e o modo compacto de ícones; a preferência fica salva no navegador;',
        '<b>Unidade ativa</b> — exibida no topo com um ícone de localização. Usuários vinculados '
        'a mais de uma unidade — e administradores — veem o botão <b>Trocar</b> ao lado '
        '(seção 3.3);',
        '<b>Notificações</b> — o sino na barra superior mostra o contador de avisos não lidos e '
        'abre o dropdown com as últimas notificações (seção 8);',
        '<b>Painel Admin</b> — atalho em forma de engrenagem, visível para administradores;',
        '<b>Aparência</b> — um único seletor (ícone de paleta) reúne o tema claro/escuro e a '
        'cor da interface (Azul Senac padrão, Verde, Turquesa, Roxo, Rosa, Vermelho, Laranja '
        'ou Grafite); a escolha fica salva no navegador;',
        '<b>Novidades</b> — o rodapé exibe a versão do sistema; o link abre o histórico de '
        'novidades, com cada versão abrindo e fechando com um clique (a versão em execução '
        'nasce aberta).',
    ]),
    ('nota', 'Campos com asterisco vermelho (*) são obrigatórios. Ações destrutivas — como '
             'excluir reservas, fichas ou pedidos — sempre pedem confirmação antes de executar. '
             'Mensagens coloridas no topo do conteúdo indicam o resultado: verde (sucesso), '
             'vermelho (erro), amarelo (aviso) e azul (informação).'),

    # ================================================================ 3
    ('h1', '3. Perfis de acesso e permissões'),
    ('h2', '3.1 Papéis do sistema'),
    ('p', 'O acesso às funcionalidades é controlado por <b>papéis (perfis)</b> com permissões '
          'granulares. Ao ser cadastrado, cada usuário recebe um papel principal; a permissão '
          'efetiva define o que aparece no menu e quais ações estão disponíveis. Os papéis '
          'padrão são:'),
    ('table',
     ['Papel', 'O que pode fazer'],
     [
         ['Super Administrador', 'Acesso irrestrito a todas as funcionalidades, incluindo '
          'papéis, unidades, tokens de API e o checklist de configuração inicial. Não pode ser '
          'editado por outros papéis.'],
         ['Administrador', 'Gestão de usuários, unidades, salas, categorias, cursos, '
          'disciplinas, feriados e tokens da API; aprova, edita, cancela e exclui quaisquer '
          'reservas; acesso ao módulo Cozinha; configura o aviso de sobrecarga de professor e '
          'consulta a auditoria de segurança.'],
         ['Gestor', 'Operação completa de reservas (ver todas, criar, editar, aprovar, cancelar '
          'e excluir), gestão de salas e cursos, horas extras completas e exportações.'],
         ['Analista', 'Cria e edita as próprias reservas, aprova reservas pendentes, lança e '
          'edita horas extras e exporta relatórios.'],
         ['Professor', 'Cria, visualiza, edita e cancela as próprias reservas — que nascem '
          '<b>Pendentes</b> para aprovação da gestão; consulta salas e cursos; exportações '
          'básicas.'],
         ['Assistente/Logística', 'Mesmo alcance do Professor, sem o fluxo de aprovação: '
          'cria, visualiza, edita e cancela as próprias reservas — normalmente Aprovadas, '
          'mas Pendentes em caso de conflito de professor ou carga diária acima do limite — '
          'e consulta salas e cursos.'],
     ],
     [105, 378],
     'Tabela 1 — Papéis padrão do sistema e alcance de cada um.'),
    ('h2', '3.2 Módulos adicionais (papéis extra)'),
    ('p', 'Além do papel principal, o usuário pode receber módulos adicionais no cadastro — a '
          'permissão efetiva é a soma dos dois. O adicional padrão é o <b>Módulo Cozinha</b>, '
          'que libera Ficha Técnica, Preparações e Compras para quem mantém o papel original '
          '(por exemplo, um professor de gastronomia). A atribuição é feita pelo administrador '
          'na tela de usuários (seção 14.2).'),
    ('h2', '3.3 Multi-unidade: alternar a unidade ativa'),
    ('p', 'Todo usuário está vinculado a uma ou mais unidades, definidas pelo administrador no '
          'cadastro (seção 14.2). Quem tem um único vínculo fica fixado nele; quem tem vários '
          'vínculos — ou é super administrador — alterna a unidade ativa pelo botão '
          '<b>Trocar</b>, ao lado do nome da unidade no topo da tela:'),
    ('ol', [
        'Clique em <b>Trocar</b>, ao lado do nome da unidade ativa;',
        'Selecione a unidade desejada na lista — a unidade atual aparece marcada com um ✓ e '
        'não é clicável; super administradores veem todas as unidades ativas, os demais usuários '
        'veem apenas as próprias;',
        'O sistema confirma a mudança e todas as telas passam a exibir os dados da nova unidade.',
    ]),
    ('atencao', 'Ao alternar de unidade, tudo muda junto: salas, reservas, cursos, feriados, '
                'usuários e os dados de Cozinha e Financeiro. Confira a unidade ativa antes de '
                'lançar ou cadastrar qualquer informação.'),

    # ================================================================ 4
    ('h1', '4. Painel (tela inicial)'),
    ('p', 'O Painel é a primeira tela após o login. Ele mostra o resumo das reservas aprovadas '
          'de hoje na unidade ativa, organizado em uma seção para cada categoria de sala '
          'cadastrada (Sala de Aula, Auditório, Laboratório etc.), com a cor e o ícone da '
          'categoria.'),
    ('ul', [
        'O período atual (Manhã, Tarde ou Noite) fica em destaque, com as reservas em '
        'andamento;',
        'Cada linha traz <b>Horário</b>, <b>Espaço</b> (código e nome da sala), <b>Curso</b> e '
        '<b>Professor</b>;',
        'As salas aparecem em ordem crescente de numeração do código (LI104 antes de LI205; '
        'LI9 antes de LI10), usando o horário apenas como desempate;',
        'O seletor <b>Visão em Lista / Visão em Cartões</b> alterna o formato de exibição (a '
        'preferência fica salva);',
        'O botão <b>Novidades</b>, com o número da versão, abre o histórico de novidades;',
        'O botão <b>Nova Reserva</b> aparece para quem tem permissão de criar reservas '
        '(seção 6.1).',
    ]),
    ('p', 'Se não houver reservas aprovadas para o período, o painel exibe a mensagem '
          '“Nenhum espaço agendado”.'),

    # ================================================================ 5
    ('h1', '5. Salas e espaços'),
    ('h2', '5.1 Consultar salas'),
    ('p', 'O menu <b>Salas</b> lista todas as salas ativas da unidade, agrupadas por andar. Cada '
          'cartão mostra nome, código, prédio, capacidade, categoria e o número de computadores '
          '(quando aplicável), com os botões <b>Detalhes</b> e <b>Disponibilidade</b>.'),
    ('p', 'Ações do topo da tela:'),
    ('ul', [
        '<b>Relatório</b> — abre o Relatório Geral de Salas e Reservas (seção 7.1), para quem '
        'tem acesso a relatórios;',
        '<b>Adicionar Sala</b> — abertura do cadastro de sala (somente com permissão; '
        'seção 14.3).',
    ]),
    ('h2', '5.2 Pesquisar salas'),
    ('p', 'A busca por critérios fica na página <b>Pesquisar Salas</b> (card no hub <b>Salas e '
          'Reservas</b> ou endereço /classrooms/search). Sem filtro aplicado, a página mostra '
          'apenas o bloco de filtros — os cartões do resultado aparecem depois de filtrar.'),
    ('p', 'Filtros disponíveis:'),
    ('ul', [
        '<b>Disponível de / até</b> — intervalo de datas: a sala precisa estar livre nos '
        'períodos marcados em <b>todos os dias</b> do intervalo; deixe a data final vazia para '
        'buscar um único dia;',
        '<b>Períodos</b> (caixas de seleção Manhã/Tarde/Noite) — marcar <b>Manhã</b> e '
        '<b>Tarde</b>, por exemplo, exclui a sala que tiver qualquer reserva em qualquer um '
        'dos dois períodos, em qualquer dia do intervalo;',
        '<b>Tipo de Sala</b> — restringe a uma categoria;',
        '<b>Mostrar apenas salas disponíveis AGORA</b> — filtra pelas salas livres no horário '
        'corrente; o filtro é aplicado na hora em que é marcado ou desmarcado, sem depender do '
        'botão Filtrar.',
    ]),
    ('p', 'Clique em <b>Filtrar</b> para aplicar (o botão habilita quando há critério '
          'preenchido) ou use a borracha para limpar os critérios. O resultado vem com um '
          'aviso descrevendo o filtro aplicado e os mesmos cartões da listagem.'),
    ('p', 'Ação do topo da tela: <b>Exportar PDF</b> — baixa o relatório de salas com os '
          'filtros aplicados (inclusive o intervalo de datas, descrito no cabeçalho do '
          'relatório), no padrão visual do SIGerE, com indicadores (salas listadas, capacidade '
          'total, salas com computadores e prédios) e a tabela completa.'),
    ('h2', '5.3 Detalhes da sala'),
    ('p', 'Clique em <b>Detalhes</b> no cartão da sala para ver o tipo, a descrição e a tabela '
          'de <b>Próximas Reservas</b> (aprovadas e pendentes, de hoje em diante), em que cada '
          'linha tem o botão de detalhes (olho) que abre a reserva completa — para quem tem '
          'acesso a ela. Botões disponíveis:'),
    ('ul', [
        '<b>Disponibilidade</b> — abre o calendário da sala;',
        '<b>Reservar</b> — abre a tela de nova reserva com esta sala já selecionada (requer '
        'permissão de criar reservas);',
        '<b>Editar</b> — cadastro da sala (somente com permissão de administração).',
    ]),
    ('h2', '5.4 Disponibilidade e exportação'),
    ('p', 'A tela <b>Disponibilidade</b> exibe apenas reservas aprovadas, em três visualizações '
          'alternáveis pelos botões <b>Dia</b>, <b>Semana</b> e <b>Mês</b>. Use <b>Anterior</b> '
          'e <b>Próximo</b> para navegar no calendário. Nas visões de <b>Semana</b> e <b>Mês</b>, '
          'cada dia reservável ganha um <b>+</b> no canto oposto ao número: clicá-lo abre a '
          'criação de reserva com a sala e a data do dia já preenchidas. Domingos e feriados '
          'ativos da unidade ganham uma faixa com o nome e ficam sem o atalho; o sábado segue '
          'reservável.'),
    ('p', 'Ao clicar em uma reserva — nas pílulas das visões de semana e mês, ou no botão '
          '<b>Detalhes</b> da visão de dia — um banner é exibido com o bloco de data (dia, ano e '
          'horário) ao lado do título, da situação, do curso, da disciplina, do professor, de '
          'quem reservou e da descrição. O botão <b>Ver detalhes completos</b> aparece para quem '
          'tem acesso à reserva; os demais consultam o banner e fecham.'),
    ('p', 'O botão <b>Exportar Reservas do Dia/Semana/Mês (PDF)</b> gera o relatório do período '
          'exibido no padrão visual do SIGerE: cabeçalho com a unidade e a data de emissão, '
          'cartões de indicadores (reservas, horas reservadas, dias com atividade e quantas '
          'ainda vão ocorrer) e a tabela agrupada dia a dia, com faixas de data; reservas já '
          'ocorridas aparecem em cinza riscado.'),

    # ================================================================ 6
    ('h1', '6. Reservas'),
    ('h2', '6.1 Criar uma reserva'),
    ('p', 'Acesse <b>Reservas &gt; Nova Reserva</b> (ou o botão <b>Reservar</b> em uma sala / '
          '<b>Nova Reserva</b> no painel). Preencha o formulário:'),
    ('table',
     ['Campo', 'Obrigatório', 'Preenchimento'],
     [
         ['Sala', 'Sim', 'Selecione a sala desejada (apenas salas ativas da unidade).'],
         ['Curso', 'Sim', 'Curso vinculado à reserva; a lista traz apenas os cursos da unidade.'],
         ['Disciplina', 'Não', 'Ao escolher um curso, a lista mostra apenas as disciplinas dele.'],
         ['Professor', 'Não', 'Docente responsável pela atividade. No fluxo do papel Professor, '
          'o campo já vem designado a você mesmo e não permite terceiros.'],
         ['Título / Assunto', 'Não', 'Nome da atividade (até 200 caracteres; letras, números e '
          'pontuação comum). Em branco, a reserva usa o nome do curso como título.'],
         ['Descrição / Finalidade', 'Não', 'Detalhes livres sobre a reserva.'],
         ['Data', 'Sim', 'Data da reserva (datas passadas são recusadas).'],
         ['Horário de Início', 'Sim', 'Hora de início (no mesmo dia, não pode já ter passado).'],
         ['Horário de Término', 'Sim', 'Deve ser posterior ao horário de início.'],
     ],
     [108, 68, 307],
     'Tabela 2 — Campos do formulário de reserva.'),
    ('ol', [
        'Escolha a sala, o curso, a disciplina e o professor;',
        'Informe título, descrição, data e horários. Ainda antes de salvar, o formulário avisa '
        'se a data é feriado, domingo ou um sábado fora do horário permitido;',
        'Clique em <b>Cadastrar Reserva</b>.',
    ]),
    ('p', 'O resultado depende das regras da seção 6.2: sem conflitos, a reserva nasce '
          '<b>Aprovada</b> — exceto para perfis com o fluxo de aprovação do papel Professor, '
          'cujo envio sempre nasce <b>Pendente</b> para avaliação da gestão; se o professor '
          'escolhido já estiver alocado em outra sala no mesmo horário, a reserva também nasce '
          '<b>Pendente</b> e o sistema explica o motivo; se a sala já estiver ocupada, o '
          'agendamento é bloqueado.'),
    ('h2', '6.2 Regras de agendamento'),
    ('table',
     ['Regra', 'Efeito'],
     [
         ['Domingos', 'Reservas bloqueadas em qualquer horário.'],
         ['Feriados', 'Reservas bloqueadas nos feriados cadastrados da unidade (seção 14.6).'],
         ['Sábados', 'Permitidos apenas pela manhã e tarde: início e término até as 18h00.'],
         ['Datas passadas', 'Não é possível reservar no passado; no dia corrente, o horário de '
          'início não pode já ter passado.'],
         ['Sala ocupada', 'Sobreposição com reserva aprovada bloqueia a criação (o fim de uma '
          'reserva pode coincidir com o início de outra).'],
         ['Professor ocupado', 'Se o professor já está em outra reserva (aprovada ou pendente) '
          'no mesmo horário, a reserva é criada como Pendente para avaliação do administrador.'],
         ['Fluxo de aprovação do Professor', 'Reservas criadas pelo papel Professor nascem '
          'Pendentes mesmo sem conflito — a gestão avalia e aprova normalmente (a Assistência '
          'não segue este fluxo).'],
         ['Carga do professor', 'Mais de 2 reservas ativas do mesmo professor no mesmo dia: a '
          'reserva é criada como Pendente e os grupos selecionados para o aviso de sobrecarga '
          '(seção 14.10) recebem um aviso para avaliar.'],
         ['Cancelamento automático', 'A reserva pendente que não é aprovada até 1 hora antes do '
          'início é cancelada automaticamente pelo servidor e o criador recebe o aviso com o '
          'motivo.'],
         ['Reservas passadas', 'Viram registro histórico somente leitura: não podem ser '
          'editadas, canceladas nem excluídas.'],
     ],
     [95, 388],
     'Tabela 3 — Regras aplicadas na criação, edição e aprovação de reservas.'),
    ('h2', '6.3 Situações da reserva'),
    ('table',
     ['Situação', 'Significado'],
     [
         ['Aprovada', 'Confirmada e ocupando a sala. Reservas sem conflitos são aprovadas '
          'automaticamente.'],
         ['Pendente', 'Aguardando análise do administrador (por conflito de professor, fluxo de '
          'aprovação do papel Professor, horário sobreposto ou carga diária do docente). Não '
          'aparece no totem, no portal nem no calendário público. Sem aprovação até 1 hora '
          'antes do início, é cancelada automaticamente.'],
         ['Cancelada', 'Desativada por decisão do usuário ou do administrador — ou pelo '
          'cancelamento automático de pendências; permanece no histórico.'],
     ],
     [80, 403],
     'Tabela 4 — Situações possíveis de uma reserva.'),
    ('h2', '6.4 Minhas Reservas'),
    ('p', 'Em <b>Reservas &gt; Minhas Reservas</b> ficam as reservas criadas por você — e '
          'também as em que você é o professor designado por outro usuário —, com abas '
          '<b>Todas</b>, <b>Aprovadas</b>, <b>Pendentes</b> e <b>Canceladas</b> (25 registros '
          'por página). As abas <b>Atuais e Futuras</b> e <b>Passadas</b> separam a listagem '
          'por período — a segunda exibe as reservas em cinza, como histórico — e cada uma tem '
          'paginação própria. Cada linha mostra data, horário, sala, título, professor, '
          'situação, a coluna <b>Origem</b> (“Criada por você” ou “Designada a você”) e o botão '
          'de detalhes; o professor designado tem acesso de leitura ao detalhe e à série da '
          'reserva.'),
    ('h2', '6.5 Todas as Reservas'),
    ('p', 'Quem tem permissão global de leitura acessa <b>Reservas &gt; Todas as Reservas</b>, '
          'com as abas <b>Atuais e Futuras</b> e <b>Passadas</b> (esta última somente leitura). '
          'Filtros combináveis:'),
    ('ul', [
        '<b>Data Inicial</b> e <b>Data Final</b>;',
        '<b>Período</b> (Manhã/Tarde/Noite) e <b>Status</b> (Aprovada/Pendente/Cancelada);',
        '<b>Sala</b>, <b>Professor</b>, <b>Curso</b> e <b>Disciplina</b>;',
        '<b>Ordenar por</b> — data (mais próxima ou mais distante), sala ou professor.',
    ]),
    ('p', 'Clique em <b>Aplicar Filtros</b> para consultar e <b>Limpar</b> para recomeçar. Além '
          'de visualizar, esta tela permite editar reservas diretamente (ícone de lápis), '
          'respeitando as permissões.'),
    ('h2', '6.6 Detalhes e ações sobre a reserva'),
    ('p', 'A tela de detalhes mostra situação, sala, curso, disciplina, professor, data e '
          'horário, quem reservou, quem aprovou e a data de registro. Os botões variam conforme '
          'a permissão e a situação:'),
    ('ul', [
        '<b>Editar</b> — abre o mesmo formulário da criação, pré-preenchido. Aparece para o '
        'dono da reserva (aprovada ou pendente) e para quem tem a permissão de editar '
        'qualquer reserva. Ao salvar, as regras são revalidadas; se passar a existir conflito '
        'de professor, a reserva volta a Pendente;',
        '<b>Aprovar Reserva</b> — analisa uma reserva pendente (permissão de aprovação). O '
        'sistema revalida as regras na aprovação: se a sala passou a ter outra reserva aprovada '
        'no horário, a aprovação é recusada e a reserva permanece pendente; se o professor já '
        'está em reserva aprovada sobreposta (outra sala), o sistema avisa e pede confirmação — '
        'confirmada, a reserva é aprovada mesmo com a sobreposição (decisão manual da gestão);',
        '<b>Cancelar Reserva</b> — libera a sala mantendo o registro no histórico (após '
        'confirmação). Aparece para o dono e para quem tem a permissão global de cancelar, em '
        'reservas aprovadas e pendentes; cancelar uma pendência apenas a tira da fila de '
        'aprovação;',
        '<b>Excluir</b> — apaga permanentemente a reserva (permissão de exclusão global, após '
        'confirmação);',
        '<b>Repetir</b> — cria uma série de reservas a partir desta (seção 6.7);',
        '<b>Gerenciar Série (N)</b> — aparece quando a reserva pertence a uma série (seção 6.8);',
        '<b>Compartilhar</b> — envia os dados da reserva por e-mail ou WhatsApp (seção 6.9);',
        '<b>Ativar notificações</b> — liga os avisos no sino para esta reserva (seção 8.2): o '
        'botão passa a exibir <b>Notificações ativadas</b> e um novo clique desliga. Aparece '
        'para o dono da reserva (ou quem tem permissão de editar qualquer reserva) apenas em '
        'reservas aprovadas e futuras.',
    ]),
    ('importante', 'Reservas passadas não exibem nenhum botão de alteração — nem para '
                   'administradores. Elas servem apenas como registro histórico.'),
    ('h2', '6.7 Repetir uma reserva (séries de aulas)'),
    ('p', 'Para criar a mesma atividade em várias datas (por exemplo, uma aula semanal), abra a '
          'reserva aprovada e futura e clique em <b>Repetir</b>.'),
    ('passo', 'Passo 1 — Definir o intervalo'),
    ('ul', [
        'A <b>Data Inicial</b> é fixada no dia seguinte ao da reserva original;',
        'Escolha a <b>Data Final</b> (o intervalo total é limitado a <b>180 dias</b>);',
        'Marque <b>Apenas {dia da semana}</b> para repetir somente no mesmo dia da semana do '
        'evento original;',
        'Marque <b>Pular Finais de Semana</b> para descartar sábados e domingos;',
        'Clique em <b>Verificar Dias</b>.',
    ]),
    ('passo', 'Passo 2 — Conferir dia a dia e agendar'),
    ('p', 'O sistema lista um cartão para cada data do intervalo, classificado como '
          '<b>Disponível</b> ou <b>Indisponível</b> com o motivo (sala ocupada, professor '
          'ocupado, domingo, feriado ou sábado fora do horário). Então:'),
    ('ul', [
        '<b>Agendar</b> — cria a reserva daquele dia individualmente;',
        '<b>Agendar Todos</b> — cria de uma vez todas as datas disponíveis;',
        '<b>Resetar</b> — volta ao passo 1 para escolher outro intervalo.',
    ]),
    ('p', 'Se a repetição deixa o professor com mais de 2 reservas no mesmo dia, a reserva '
          'daquele dia nasce <b>Pendente</b> (em vez de Aprovada) e os grupos selecionados para '
          'o aviso de sobrecarga (seção 14.10) são avisados na hora. No fluxo do papel '
          'Professor, cada reserva da série também nasce Pendente, para aprovação da gestão.'),
    ('p', 'Todas as reservas criadas ficam vinculadas na mesma série e podem ser gerenciadas em '
          'lote.'),
    ('h2', '6.8 Gerenciar uma série'),
    ('p', 'No detalhe de qualquer reserva da série (ou na tela de repetição), clique em '
          '<b>Gerenciar Série (N)</b>. A tela lista as <b>Próximas</b> reservas da série, com '
          'caixa de seleção por linha e o atalho <b>Selecionar todas</b>.'),
    ('ul', [
        '<b>Editar em lote</b> — informe novo <b>Início</b>, <b>Término</b>, <b>Sala</b> e/ou '
        '<b>Título</b> (deixe em branco o que não deve mudar) e clique em <b>Aplicar</b>. '
        'Reservas com conflito de sala ficam de fora e são informadas na mensagem de resultado;',
        '<b>Cancelar selecionadas</b> — cancela em lote, liberando as datas;',
        '<b>Excluir permanentemente</b> — apaga em lote (permissão global de exclusão, após '
        'confirmação);',
        'A tabela <b>Passadas / Canceladas</b> registra o histórico da série.',
    ]),
    ('h2', '6.9 Compartilhar uma reserva'),
    ('p', 'No detalhe de reservas aprovadas ou pendentes (não passadas nem canceladas), o botão '
          '<b>Compartilhar</b> abre uma mensagem já pronta com sala, curso, disciplina, '
          'professor, data e horário por extenso e a finalidade. Duas abas estão disponíveis:'),
    ('ul', [
        '<b>E-mail</b> — informe o destinatário (opcional) e clique em <b>Abrir no programa de '
        'e-mail</b>; o aplicativo de e-mail do próprio computador abre com a mensagem pronta;',
        '<b>WhatsApp</b> — informe o número com DDD (opcional; o código do país 55 é adicionado '
        'automaticamente) e clique em <b>Abrir no WhatsApp</b>.',
    ]),
    ('p', 'Em ambas as abas a mensagem pode ser editada antes do envio e há o botão <b>Copiar</b> '
          'para levar o texto a qualquer outro aplicativo. Nenhum envio é feito pelo servidor — '
          'quem envia é o próprio usuário.'),

    # ================================================================ 7
    # ================================================================ 7
    ('h1', '7. Relatórios'),
    ('p', 'O menu <b>Relatórios</b>, logo depois da Agenda, concentra as duas visões '
          'gerenciais das reservas da unidade — o <b>Relatório Geral</b>, pronto para '
          'apresentação, e o <b>Relatório Personalizado</b>, em que você monta a própria '
          'relação de dados. Ambos têm o botão <b>Imprimir / PDF</b> na própria página, que '
          'abre o diálogo de impressão do navegador já preparado (menu e barra superior saem '
          'fora da folha). O acesso acompanha a permissão de ver todas as reservas.'),
    ('h2', '7.1 Relatório Geral'),
    ('p', 'O <b>Relatório Geral</b> apresenta o panorama das reservas da unidade no período '
          'escolhido (padrão: mês corrente; ajuste pelas datas <b>Data Inicial</b> e <b>Data '
          'Final</b> e clique em <b>Atualizar</b>):'),
    ('ul', [
        '<b>Indicadores</b> — reservas aprovadas (com pendentes e canceladas), horas '
        'reservadas, salas utilizadas de quantas estão ativas e docentes envolvidos;',
        '<b>Gráficos</b> — reservas por status, por período do dia, por dia da semana e '
        'horas reservadas por sala;',
        '<b>Ocupação por sala</b> — reservas, horas e a participação de cada sala nas horas '
        'reservadas do período;',
        '<b>Reservas por curso</b> e <b>Carga por docente</b> — totais com participação '
        'percentual; reservas sem curso ou sem professor aparecem como linha própria.',
    ]),
    ('h2', '7.2 Professores e cursos'),
    ('p', 'Na base da página, o quadro <b>Professores e cursos</b> relaciona cursos e '
          'docentes em duas abas: <b>Professores por curso</b> — cada curso com o total de '
          'horas do período e, abaixo, cada professor que ministrou nele com as horas que '
          'contribuiu e a participação no total do curso — e <b>Cursos por professor</b>, a '
          'visão invertida — cada professor com a carga total dele e, abaixo, quanto cada '
          'curso contribuiu para ela.'),
    ('h2', '7.3 Relatório Personalizado'),
    ('p', 'No <b>Relatório Personalizado</b> você monta a própria relação de reservas '
          'combinando os filtros e clicando em <b>Gerar Relatório</b>:'),
    ('ul', [
        '<b>Período</b> (datas inicial e final) e <b>ordenação</b> (crescente ou '
        'decrescente);',
        '<b>Status</b> — aprovadas, pendentes e/ou canceladas; nada marcado inclui todos;',
        '<b>Sala</b>, <b>Professor</b>, <b>Curso</b> e <b>Disciplina</b> — restrições '
        'individuais;',
        '<b>Período do dia</b> — manhã, tarde e/ou noite; nada marcado inclui o dia '
        'inteiro;',
        '<b>Buscar no título</b> — texto livre no assunto da reserva;',
        '<b>Agrupar por</b> — data, sala, professor, curso, disciplina ou sem agrupamento; '
        'cada grupo vira uma faixa na tabela com a contagem de reservas e as horas '
        'somadas.',
    ]),
    ('p', 'O resultado traz os indicadores do filtro (reservas, horas somadas, salas e '
          'professores diferentes) e a relação completa das reservas com data, horário, '
          'sala, título, professor, curso, disciplina e status; a descrição dos filtros '
          'aplicados fica sob o título da página. Por ser uma tabela larga, a impressão sai '
          'em paisagem.'),
    ('nota', 'Quem usava o link antigo do relatório (/reservations/relatorio) é levado '
             'automaticamente ao Relatório Geral, com os filtros preservados.'),

    # ================================================================ 8
    ('h1', '8. Notificações'),
    ('p', 'O sistema avisa no próprio sino — e, opcionalmente, por e-mail — sobre atividades '
          'reservadas, mudanças no status das reservas e pendências aguardando aprovação. '
          'Este capítulo descreve o lado de quem recebe os avisos; a configuração dos avisos '
          'de sobrecarga de professor no Painel Admin está na seção 14.10.'),
    ('h2', '8.1 O sino e a tela de notificações'),
    ('p', 'O sino na barra superior exibe um contador vermelho com as notificações não lidas, '
          'atualizado automaticamente a cada minuto — o número aparece também no título da aba '
          'do navegador. Ao clicar no sino, abre-se um dropdown com as 8 notificações mais '
          'recentes, destacando as não lidas; clicar num aviso o marca como lido e abre o '
          'destino (o detalhe da reserva para o criador; o calendário no dia da atividade para '
          'os demais destinatários). No rodapé do dropdown fica <b>Marcar todas como lidas</b>.'),
    ('p', 'A opção <b>Ver todas</b> abre a tela <b>Notificações</b>, com os avisos mais '
          'recentes primeiro (50 por página) e as ações <b>Marcar como lida</b>, <b>Marcar '
          'todas como lidas</b> e <b>Limpar lidas</b> — esta remove permanentemente os avisos '
          'já lidos, após confirmação (a ação não pode ser desfeita).'),
    ('nota', 'Avisos já lidos continuam na lista até serem removidos com <b>Limpar lidas</b> — '
             'marcar como lida não apaga nada. Notificações lidas há mais de 90 dias saem '
             'automaticamente na limpeza periódica do sistema.'),
    ('h2', '8.2 Quem recebe avisos e quando'),
    ('p', 'Os avisos de atividade próxima são <b>opt-in por reserva</b>: nascem desativados e '
          'ninguém é notificado até que alguém os configure na seção <b>Notificações</b> do '
          'formulário de criar ou editar a reserva — escolhendo os marcos de aviso e os '
          'destinatários (usuários individuais e grupos de notificação). O criador da reserva '
          'entra como destinatário por padrão e pode ser desmarcado.'),
    ('ul', [
        '<b>Marcos de aviso</b> — no dia da atividade (às 07:00), 7 dias antes, 24 horas '
        'antes e 1 hora antes do início; o mais iminente vencido dispara o aviso e os '
        'anteriores ficam absorvidos;',
        '<b>Mudança de status</b> — o criador é avisado quando a reserva dele é aprovada ou '
        'cancelada (a ação feita por ele mesmo não gera aviso) — inclusive pelo cancelamento '
        'automático de pendências (seção 6.2) — e quando ela é excluída permanentemente;',
        '<b>Lembretes de pendência</b> — os aprovadores da unidade são avisados de reservas '
        'pendentes aguardando aprovação, 24 e 48 horas após a criação.',
    ]),
    ('p', 'Os avisos de atividade próxima chegam aos destinatários escolhidos no formulário '
          'da reserva — usuários individuais e grupos de notificação; o criador entra por '
          'padrão (desmarcável) e o professor designado só recebe se for selecionado — e os '
          'lembretes de pendência vão aos aprovadores da unidade.'),
    ('importante', 'Desativar as notificações de uma reserva não apaga os avisos já criados no '
                   'sino — apenas interrompe os próximos.'),
    ('h2', '8.3 Notificações por e-mail'),
    ('p', 'Além do sino, o usuário pode receber os avisos também por e-mail: o interruptor '
          '<b>Receber notificações também por e-mail</b> fica no <b>Meu Perfil</b> (seção '
          '2.4) e vem ativado por padrão. Vários avisos na mesma rodada chegam em um único '
          'e-mail com assunto de resumo e link para o sistema; a limpeza periódica também '
          'remove avisos de reservas passadas há mais de 30 dias. A configuração do servidor '
          'de e-mail é feita na implantação (docs/implantacao-producao.md).'),

    # ================================================================ 9
    ('h1', '9. Calendário de reservas'),
    ('p', 'O <b>Calendário</b> (menu Geral) exibe as reservas aprovadas da unidade em cartões '
          'agrupados por data e por andar. Ao abrir, ele carrega automaticamente as reservas de '
          'hoje no período atual.'),
    ('p', 'Filtros combináveis no painel <b>Filtros de Reserva</b>:'),
    ('ul', [
        '<b>Data Inicial</b> e <b>Data Final</b> — intervalo de datas;',
        '<b>Período</b> — Todos, Manhã, Tarde ou Noite;',
        '<b>Sala</b>, <b>Professor</b>, <b>Curso</b> e <b>Disciplina</b> — restringem o '
        'resultado;',
        '<b>Aplicar Filtros</b> executa a consulta; <b>Limpar</b> remove os critérios;',
        '<b>Exportar PDF</b> — baixa em PDF as aulas dos filtros atuais; quem não tem a '
        'permissão de exportar dados não vê o botão.',
    ]),
    ('p', 'Cada cartão mostra código da sala, horário, título, curso e professor, com a cor da '
          'categoria da sala. Quem pode ver todas as reservas (ou é o criador/professor da '
          'reserva) clica no cartão para abrir o detalhe; para os demais usuários, o cartão é '
          'apenas informativo — sem clique.'),
    ('p', 'O botão <b>Exportar PDF</b> gera o arquivo <b>aulas_INÍCIO_a_FIM.pdf</b> (ex.: '
          'aulas_2026-10-01_a_2026-10-31.pdf) na identidade visual dos relatórios: faixa de '
          'marca com a unidade e a hora de emissão, período e filtros aplicados sob o título, '
          'indicadores em cartões (aulas, horas de aula, dias com aula e salas diferentes) e '
          'tabela agrupada dia a dia, com faixas de data e as aulas já ocorridas em cinza '
          'riscado.'),

    # ================================================================ 10
    ('h1', '10. Portal público e totem digital'),
    ('p', 'As páginas desta seção não exigem login e servem a alunos, visitantes e TVs de '
          'corredor. Quando a instituição tem mais de uma unidade ativa, as páginas públicas '
          'exibem um seletor de unidade (também aceito na própria URL, pelo parâmetro '
          '<b>?unity=</b>). A unidade escolhida — pela lista ou pela detecção de unidade '
          'próxima — fica memorizada na sessão do visitante: navegar entre as páginas pelo menu '
          'não reseta a seleção.'),
    ('h2', '10.1 Página inicial pública'),
    ('p', 'A home pública funciona na própria página, em cards: o card de <b>Buscar Minha '
          'Aula</b> traz o formulário completo (termo, data e unidade) e leva direto ao '
          'resultado; o card do <b>Cronograma</b> mostra a prévia das próximas aulas do dia, '
          'com o selo <b>Agora</b> nas aulas em andamento, o seletor de unidade e o botão '
          '<b>Ver dia completo</b>; e o card <b>Entrar no sistema</b> traz o formulário de '
          'login completo (e-mail e senha, com mostrar/ocultar), sem página separada. Quem já '
          'está logado é levado direto ao painel.'),
    ('p', 'No topo, a faixa <b>Agora no campus</b> resume o período corrente (manhã, tarde ou '
          'noite): quantas aulas estão em andamento e qual é a próxima, com horário, sala e '
          'atalho para o cronograma completo.'),
    ('h2', '10.2 Cronograma do dia'),
    ('p', 'A página <b>Cronograma</b> lista as aulas aprovadas da data escolhida em três '
          'colunas: <b>Manhã</b>, <b>Tarde</b> e <b>Noite</b> (a aula entra no período em que '
          'começa). Cada item mostra horário, código da sala, título, curso, disciplina e '
          'professor. No dia de hoje, o cartão do período em curso fica em destaque, com o selo '
          '<b>Agora</b>; nos demais dias, nenhum período é destacado. No campo de data, o rótulo '
          'indica “Hoje” ou o nome do dia da semana selecionado.'),
    ('p', 'No celular, uma barra fixa de atalhos <b>Manhã / Tarde / Noite</b> — com a contagem '
          'de aulas de cada período — fica presa abaixo do topo enquanto a página rola, levando '
          'direto ao período desejado.'),
    ('h2', '10.3 Buscar minha aula'),
    ('p', 'Em <b>Buscar Minha Aula</b>, o aluno informa o que procura (título da aula, curso, '
          'disciplina, professor ou código da sala) e a data. O resultado lista as aulas '
          'aprovadas correspondentes ao dia informado, com os mesmos dados do cronograma.'),
    ('h2', '10.4 Buscar salas e professores'),
    ('p', 'A busca geral (<b>Buscar Salas e Professores</b>) tem dois modos:'),
    ('ul', [
        '<b>Sala</b> — pesquisa por nome ou código; o resultado traz nome, código, prédio, '
        'andar e capacidade;',
        '<b>Professor</b> — pesquisa por nome; o resultado traz nome, departamento e matrícula.',
    ]),
    ('h2', '10.5 Totem digital (TV de corredor)'),
    ('p', 'O <b>Totem</b> é um painel de ocupação de salas para TVs, acessível pelo endereço do '
          'totem de cada unidade (formato <b>/totem/?unity=ID</b>). Não há interação: a tela se '
          'atualiza sozinha a cada 5 minutos.'),
    ('ul', [
        '<b>Cabeçalho</b> — data completa, relógio, nome da unidade e clima em tempo real da '
        'cidade da unidade;',
        '<b>Blocos por categoria</b> — a tela se monta a partir das categorias de sala '
        'cadastradas, usando a cor e o ícone de cada uma. Categorias sem atividade no recorte '
        'não aparecem;',
        '<b>Janela de exibição</b> — cada categoria define seu recorte: <b>Período atual</b> '
        '(manhã, tarde ou noite; o andar aparece no cartão de cada reserva) ou <b>Próximos '
        '7 dias</b> (configurado no cadastro da categoria, seção 14.4);',
        '<b>Cartões de reserva</b> — código da sala em destaque, horário, professor, curso, '
        'disciplina e assunto;',
        '<b>Tema automático</b> — claro entre 6h e 18h e escuro no restante do dia;',
        '<b>Tudo em uma única página</b> — todas as categorias ficam empilhadas na mesma '
        'tela; se o conteúdo não couber na altura, o totem reduz a escala até tudo aparecer '
        'de uma vez, sem rolagem automática e sem animação (leve o suficiente para rodar em '
        'Raspberry Pi). Em celulares a página rola normalmente.',
    ]),
    ('p', 'Sem atividade em andamento, o totem exibe “Nenhuma atividade em andamento no '
          'momento”.'),

    # ================================================================ 11
    ('h1', '11. Financeiro — Hora Extra'),
    ('p', 'O módulo <b>Hora Extra</b> (menu Financeiro) registra as horas extras docentes para '
          'pagamento. A listagem traz <b>Professor</b>, <b>Mês de Referência</b>, <b>Nível</b>, '
          '<b>Dias Selecionados</b>, <b>Turno</b>, <b>Código Orçamentário</b>, <b>Horas</b> '
          '(em horas e minutos, ex.: 4h30) e <b>Valor hora/aula</b>, com 25 registros por '
          'página. O ícone de olho abre o resumo completo do lançamento, incluindo a '
          '<b>Data do Lançamento</b>.'),
    ('h2', '11.1 Consultar lançamentos'),
    ('ul', [
        '<b>Mês de Referência</b> — a consulta abre no mês da janela de lançamento; a lista '
        'também oferece “Todos os meses” e os meses já lançados;',
        '<b>Professor</b> — filtra por docente;',
        '<b>Filtrar</b> aplica a combinação; <b>Limpar</b> volta ao mês da janela;',
        'Lançamentos de um mês <b>fechado</b> exibem um cadeado com o aviso correspondente.',
    ]),
    ('h2', '11.2 Lançar uma hora extra'),
    ('p', 'Clique em <b>Nova Hora Extra</b> e preencha:'),
    ('table',
     ['Campo', 'Obrigatório', 'Preenchimento'],
     [
         ['Professor', 'Sim', 'Docente da unidade ativa.'],
         ['Nível de Ensino', 'Sim', 'Técnico, Superior, FIC, FIC I, FIC II ou FIC III.'],
         ['Tipo de Curso', 'Sim', 'Texto livre (até 60 caracteres) — ex.: Técnico, '
          'Superior, FIC.'],
         ['Carga Horária Semanal', 'Sim', 'Informada e exibida em horas e minutos inteiros '
          '(ex.: 4h30) — em toda a tela e na planilha.'],
         ['Valor H/a', 'Sim', 'Valor da hora/aula em reais, aceitando vírgula ou ponto decimal '
          '(ex.: 15,50).'],
         ['Código Orçamentário', 'Sim', '9 ou 14 dígitos; a máscara com pontos '
          '(xx.xx.xxxx.x) é aplicada automaticamente ao digitar.'],
         ['Turno', 'Sim', 'Matutino, Vespertino ou Noturno.'],
         ['Mês de Referência', '—', 'Derivado automaticamente pela janela de lançamento (ver '
          'regras abaixo); não é escolhido no formulário.'],
         ['Múltiplas Datas', 'Não', 'Calendário de seleção múltipla limitado ao mês de '
          'referência; apenas os dias são gravados (ex.: 10, 17, 25).'],
         ['Justificativa', 'Não', 'Texto curto (até 100 caracteres).'],
         ['Observação', 'Não', 'Texto livre (até 500 caracteres); sai na planilha de '
          'exportação.'],
     ],
     [118, 68, 297],
     'Tabela 5 — Campos do lançamento de Hora Extra.'),
    ('p', 'Clique em <b>Lançar Hora Extra</b> para gravar. O mês de referência do lançamento é '
          'definido pela <b>janela 20→20</b>:'),
    ('ul', [
        'Tudo que é lançado <b>entre o dia 20 do mês anterior e o dia 20 do mês corrente</b> '
        'conta para o mês corrente;',
        'Do dia 21 em diante, o lançamento conta para o mês seguinte;',
        'Não há bloqueio por prazo: enquanto o mês <b>não for fechado</b>, seus lançamentos '
        'podem ser editados e excluídos livremente.',
    ]),
    ('h2', '11.3 Exportar a planilha'),
    ('p', 'Com pelo menos o <b>Mês de Referência</b> ou o <b>Professor</b> selecionado, clique em '
          '<b>Exportar</b>. O arquivo Excel gerado (<b>overtime_export.xlsx</b>) preenche o '
          'modelo institucional da folha de pagamento de hora extra com os lançamentos '
          'filtrados: professor, nível, carga em <b>hora e minutos inteiros</b> (4h30), valor, '
          'datas, turno, código orçamentário e justificativa.'),
    ('h2', '11.4 Fechar o mês'),
    ('p', 'Com a permissão apropriada, o botão <b>Fechar Mês</b> encerra os lançamentos do mês '
          'em consulta: grava o fechamento, <b>bloqueia a edição e a exclusão</b> de todos os '
          'lançamentos daquele mês (que passam a exibir cadeado) e <b>baixa a planilha final</b> '
          'do mês na hora. O fechamento é por unidade e fica registrado com data e responsável; '
          'mês fechado não reabre e a consulta do mês exibe o aviso de somente leitura.'),

    # ================================================================ 12
    ('h1', '12. RH — Vale-Transporte'),
    ('p', 'O módulo <b>Vale-Transporte</b> (menu RH) coleta, a cada mês, a intenção de uso do VT '
          'de cada colaborador e gera as planilhas de pagamento. O fluxo tem duas pontas:'),
    ('ul', [
        '<b>Colaborador</b> (sem login) responde o formulário público do pedido de VT da sua '
        'unidade;',
        '<b>RH</b> acompanha as respostas em <b>Pedidos VT</b>, corrige o que for necessário, '
        'exporta as planilhas por grupo e acompanha o <b>Relatório</b>.',
    ]),
    ('atencao', 'Antes de divulgar o formulário, o administrador precisa cadastrar as '
                '<b>Empresas de Ônibus</b> com as tarifas vigentes e definir as '
                '<b>Configurações do Pedido</b> (seção 12.6).'),
    ('h2', '12.1 Colaborador: preencher o pedido de VT'),
    ('p', 'O RH divulga o link do formulário público da unidade (o botão <b>Copiar link do '
          'formulário</b> em Pedidos VT gera o link pronto). A página indica a unidade e, quando '
          'configurada, a data limite — após o prazo, o formulário aparece encerrado.'),
    ('ol', [
        '<b>Identificação</b> — informe o <b>E-mail</b> e clique em <b>Buscar</b>. Se ele '
        'corresponder a uma conta ativa do sistema, a conta é confirmada na tela (primeiro '
        'nome e vínculo) e nome, matrícula e vínculo são preenchidos pelo cadastro no envio '
        '(quem já está logado no sistema já entra identificado). E-mail sem conta no '
        'sistema: nome, matrícula e e-mail ficam livres para digitação;',
        '<b>Deseja Vale-Transporte para o mês?</b> — responda <b>Sim</b> ou <b>Não</b>. '
        'Respondendo “Não”, basta clicar em <b>Enviar pedido</b>;',
        'Respondendo “Sim”, selecione o <b>Vínculo</b> (Técnico-Administrativo ou Professor) e '
        'a quantidade de empresas de ônibus usadas no deslocamento (1 ou 2);',
        'Para cada empresa, informe: a empresa de ônibus, o valor do vale (tarifa) vigente, o '
        'trajeto (<b>Somente Volta</b> ou <b>Ida e Volta</b>) e o número de vales necessários '
        '(de 1 a 49). Técnicos-administrativos podem usar o botão <b>Usar valor base</b> quando '
        'o RH configurou os números padrão;',
        'Clique em <b>Enviar pedido</b>. A confirmação é exibida na tela.',
    ]),
    ('h2', '12.2 RH: acompanhar os pedidos'),
    ('p', 'A tela <b>Pedidos VT</b> lista as respostas recebidas pela unidade, com data, '
          'colaborador (nome e matrícula), e-mail, se é optante, vínculo, empresas selecionadas '
          '(com tarifa e trajeto ao passar o mouse), total de passes e valor total.'),
    ('p', 'Recursos disponíveis:'),
    ('ul', [
        '<b>Copiar link do formulário</b> — copia o endereço público da unidade para '
        'divulgação;',
        '<b>Filtros</b> — busca por nome/e-mail/matrícula, vínculo, “Deseja VT” (Sim/Não), '
        'ordenação (mais recentes, nome, matrícula, valor total) e a opção de esconder não '
        'optantes com valor zero;',
        '<b>Editar</b> (lápis) — corrige qualquer campo do pedido (seção 12.3);',
        '<b>Excluir</b> (lixeira) — remove um pedido inválido, após confirmação.',
    ]),
    ('h2', '12.3 RH: corrigir um pedido'),
    ('p', 'Em <b>Editar pedido</b>, o RH ajusta a identificação (e-mail, nome, matrícula, deseja '
          'VT), o vínculo e os dados de cada empresa (empresa, tarifa, trajeto e número de '
          'vales). Os totais de passes e de reais são recalculados automaticamente. Clique em '
          '<b>Salvar alterações</b> para gravar.'),
    ('h2', '12.4 RH: exportar a planilha de pagamento'),
    ('p', 'O cartão <b>Exportar planilha de pagamento</b> gera o arquivo Excel do mês, '
          'preenchendo o modelo institucional com <b>Matrícula</b>, <b>Nome</b> e <b>Valor '
          'Total</b> de cada colaborador:'),
    ('ol', [
        'Selecione o <b>Grupo</b> de colaboradores: Todos os grupos, Técnico-Administrativo ou '
        'Professores;',
        'Clique em <b>Exportar</b>;',
        'O arquivo é gerado em ordem alfabética. São incluídos apenas os pedidos optantes por '
        'VT com total de passes maior que zero, dentro do grupo escolhido.',
    ]),
    ('atencao', 'O modelo institucional suporta até 72 linhas por arquivo. Acima disso, apenas '
                'as 72 primeiras em ordem alfabética são exportadas e o sistema alerta.'),
    ('h2', '12.5 RH: relatório do período'),
    ('p', 'A tela <b>Relatório</b> consolida o ciclo do VT da unidade, com botão '
          '<b>Imprimir / PDF</b>:'),
    ('ul', [
        '<b>Indicadores</b> — pedidos recebidos, optantes com percentual de adesão, vales '
        'necessários e investimento estimado (com média por optante);',
        '<b>Gráficos</b> — distribuição de “Deseja VT no mês”, optantes por vínculo, trajetos '
        '(Somente Volta × Ida e Volta), investimento por empresa e empresas por pedido;',
        '<b>Resumos</b> — tabela por empresa de ônibus (colaboradores, vales, investimento e '
        'participação) e planilha de pagamento por grupo;',
        '<b>Conferência do RH</b> — total de colaboradores identificados, maior pedido '
        'individual e alertas de e-mails ou matrículas repetidas.',
    ]),
    ('h2', '12.6 Administração: empresas, tarifas e configurações'),
    ('p', 'Dois cadastros no Painel Admin sustentam o formulário público:'),
    ('ul', [
        '<b>Empresas de Ônibus</b> — cadastre o nome da empresa e se ela aparece no formulário '
        'público; dentro de cada empresa, registre as tarifas como pares identificação + valor '
        '(ex.: “Patamar 3” + 7,24, com vírgula decimal). A exclusão de uma empresa não afeta '
        'pedidos antigos;',
        '<b>Configurações do Pedido VT</b> — defina o número base de vales para Somente Volta e '
        'para Ida e Volta (usados pelo botão “Usar valor base” do formulário) e a data de '
        'fechamento, que encerra automaticamente o preenchimento na data limite.',
    ]),
    ('h2', '12.7 Vale Alimentação — Professores'),
    ('p', 'No menu <b>RH &gt; Vale Alimentação</b> fica o lançamento de dias trabalhados '
          'docentes, organizado por <b>mês de referência</b>. Selecione o <b>Professor</b>, o '
          '<b>Mês de Referência</b> (o mês corrente vem selecionado) e informe os <b>Dias '
          'Trabalhados</b> (de 1 a 999); clique em <b>Adicionar</b> — o registro entra na '
          'listagem logo abaixo, com o mês e a data do lançamento. Lançamentos anteriores à '
          'coluna de mês aparecem com “—”.'),
    ('p', 'A caixa <b>Importar dos Agendamentos</b> preenche a listagem automaticamente: '
          'escolha o mês e clique em <b>Listar Professores</b> — o sistema cria um lançamento '
          'para cada professor com agendamento aprovado no mês, com a quantidade de dias '
          'distintos de aula (duas aulas no mesmo dia contam uma vez). Quem já possui '
          'lançamento no mês é mantido como está, então repetir o clique não duplica. A caixa '
          'de <b>filtro</b> acima da listagem restringe os registros por professor e por mês — '
          'a <b>Exportação</b> respeita os filtros ativos. O botão <b>Detalhes</b> (olho) abre '
          'as informações completas do lançamento: professor, mês, dias, data e o responsável '
          'pelo lançamento. Com permissão de edição, o botão <b>Editar</b> (lápis) abre o '
          'lançamento para correção — inclusive do mês —, e com permissão de exclusão o botão '
          '<b>Excluir</b> (lixeira) o remove com confirmação. Cada unidade vê apenas os seus '
          'lançamentos, e quem tem acesso de consulta, mas não de lançamento, vê somente a '
          'listagem.'),
    ('h2', '12.8 Adicional Noturno — Professores'),
    ('p', 'No menu <b>RH &gt; Adicional Noturno</b> ficam os lançamentos do adicional noturno '
          'docente, organizados por <b>Mês de Referência</b> — o filtro da listagem mostra um '
          'mês por vez e a referência dos códigos <b>UO</b> das unidades está disponível na '
          'própria tela.'),
    ('passo', 'Lançar um registro'),
    ('ol', [
        'Selecione o <b>Mês de Referência</b> e escolha o <b>Professor</b> do cadastro — a '
        'matrícula é preenchida automaticamente — ou digite os dados de quem está fora do '
        'sistema;',
        'Marque o <b>Adicional Noturno</b> (Sim/Não), informe as <b>Horas/Aula</b> e os '
        '<b>Minutos</b> e confira a <b>Unidade</b> (código UO);',
        'Clique em <b>Adicionar</b> — o lançamento entra na listagem do mês, com correção '
        'individual (editar/excluir) para quem tem permissão.',
    ]),
    ('p', 'A <b>Importação da planilha</b> (.xlsx, modelo “Adicional Noturno Professores”) '
          'localiza as colunas pelo cabeçalho da primeira linha e cria um lançamento para cada '
          'linha com matrícula e professor, no mês selecionado — quem já possui lançamento no '
          'mês é mantido, então reimportar não duplica.'),
    ('p', 'A <b>Exportação</b> preenche a planilha de pagamento institucional (“TABELA PARA '
          'PAGAMENTO ADICIONAL NOTURNO PROFESSOR”) a partir da linha 5, com Matrícula, Nome, '
          'H/A, Minutos Decimais e UO Lotação (até 96 linhas por arquivo), convertendo os '
          'minutos para a base decimal do modelo (2h40 → 144; 0h40 → 24); as demais colunas '
          'seguem com as fórmulas do modelo.'),

    # ================================================================ 13
    ('h1', '13. Cozinha'),
    ('p', 'O módulo <b>Cozinha</b> digitaliza as fichas técnicas operacionais e automatiza a '
          'requisição de compra. O caminho típico é: enviar a ficha (.docx), salvar como '
          'preparação, ajustar porções e ingredientes e, antes da aula, gerar a requisição de '
          'compra.'),
    ('h2', '13.1 Enviar fichas técnicas (.docx)'),
    ('ol', [
        'Acesse <b>Cozinha &gt; Ficha Técnica</b>;',
        'Selecione um ou vários arquivos .docx no campo de envio e clique em <b>Ler arquivos</b>;',
        'Cada ficha lida fica na área “Aguardando salvamento”, com nome da preparação, '
        'equipamentos, utensílios, tempo, rendimento e ingredientes extraídos. Use '
        '<b>Ver prévia</b> para conferir;',
        'Clique em <b>Salvar Ficha Técnica</b> (ou <b>Salvar todas</b>) para gerar as '
        'preparações — elas passam a aparecer no menu <b>Preparações</b>;',
        'Fichas com problemas de leitura aparecem em “Falha na leitura” com o motivo (ex.: '
        'arquivo fora do modelo). Envie novamente o arquivo corrigido.',
    ]),
    ('p', 'As fichas salvas ficam listadas com a data, o autor e o botão <b>Baixar .docx</b>; a '
          'exclusão de uma ficha remove também a preparação gerada por ela (com confirmação).'),
    ('h2', '13.2 Criar a ficha manualmente'),
    ('p', 'O botão <b>Criar Ficha Técnica</b> abre o mesmo modelo para preenchimento manual: '
          'identificação (nome da preparação, equipamentos, utensílios, tempo de preparo e '
          'rendimento), ingredientes em linhas dinâmicas (ingrediente, especificações, '
          'quantidade e unidade) e modo de preparo com notas técnicas (observações, alergênicos '
          'e referências). Clique em <b>Salvar Ficha Técnica</b> para gerar a preparação.'),
    ('h2', '13.3 Consultar preparações'),
    ('p', 'Em <b>Preparações</b>, as receitas salvas aparecem em <b>Cards</b> ou em <b>Lista</b> '
          '(a preferência fica salva no navegador), com busca por nome. A visualização completa '
          'traz equipamentos, utensílios, tempo, rendimento, ingredientes por sub-preparação '
          '(com especificação, quantidade e unidade), modo de preparo, alergênicos, '
          'observações, referências e o acesso à ficha de origem (.docx).'),
    ('h2', '13.4 Recalcular quantidades por porções'),
    ('p', 'Quando o rendimento da ficha traz um número de porções, a tela de preparação oferece '
          'o recálculo proporcional. A base é o menor número informado — “4 a 6 porções” '
          'usa 4.'),
    ('ol', [
        'Informe <b>Porções desejadas</b> e clique em <b>Recalcular quantidades</b> para ver a '
        'prévia;',
        'Confirme com <b>Salvar quantidades</b>: a partir daí, a exibição e a requisição de '
        'compra usam os novos valores (um selo indica a escala salva);',
        'Para voltar ao rendimento original da ficha, use <b>Restaurar originais</b>.',
    ]),
    ('h2', '13.5 Editar preparação e ingredientes'),
    ('ul', [
        '<b>Editar preparação</b> — ajusta nome, equipamentos, utensílios, tempo, rendimento, '
        'modo de preparo e notas técnicas;',
        '<b>Editar ingredientes</b> — corrige ingrediente, especificações, quantidade e '
        'unidade; adiciona novas linhas; marca ingredientes para exclusão; e ativa/desativa '
        'cada item — ingredientes inativos continuam na receita, mas ficam de fora da '
        'requisição de compra;',
        '<b>Excluir</b> — remove a preparação e a ficha de origem (com confirmação).',
    ]),
    ('h2', '13.6 Gerar a requisição de compra'),
    ('ol', [
        'Acesse <b>Cozinha &gt; Compras</b> e marque as preparações da aula (há o atalho '
        '<b>Selecionar todas</b>);',
        'Clique em <b>Relatório de Ingredientes</b>: o sistema soma os ingredientes comuns das '
        'receitas (reconhecendo variações de acento, plural e detalhes entre parênteses) e '
        'converte as unidades para o padrão de compra — gramas para KG, mililitros para L e '
        'unidades para UN. Água não entra na lista e ingredientes inativos são ignorados;',
        'Preencha os <b>Dados</b> da requisição: Professor responsável, Data da aula, Curso e '
        'Período;',
        'Confira a tabela consolidada (PRODUTO, QUANTIDADE, UNIDADE e DETALHES com a quebra por '
        'preparação) e clique em <b>Exportar Requisição (.xlsx)</b>.',
    ]),
    ('p', 'O arquivo Excel gerado preenche o modelo institucional “Requisição de Compra — '
          'Gastronomia” com os dados da aula e a lista de produtos; a coluna OBSERVAÇÃO sai em '
          'branco para preenchimento posterior.'),

    # ================================================================ 14
    ('h1', '14. Administração'),
    ('p', 'O <b>Painel Admin</b> (engrenagem no topo) concentra os cadastros do sistema. A '
          'página inicial do painel apresenta cartões-atalho com contadores e o acesso a cada '
          'seção descrita a seguir.'),
    ('h2', '14.1 Checklist de configuração inicial'),
    ('p', 'Na primeira implantação, o super administrador vê um checklist de 8 passos: unidade, '
          'categorias, salas, professores, funcionários, cursos, disciplinas e feriados. Cada '
          'item mostra o andamento, leva direto ao cadastro correspondente pelo botão '
          '<b>Cadastrar</b> e some da lista quando concluído.'),
    ('h2', '14.2 Usuários'),
    ('p', 'Em <b>Usuários</b> estão os cadastros de professores e funcionários, com busca por '
          'nome, filtro por tipo, ordenação (papel, nome, matrícula ou status) e a opção de '
          'exibir contas desativadas.'),
    ('passo', 'Cadastrar um usuário'),
    ('ol', [
        'Clique em <b>Cadastrar Usuário</b> (ou nos atalhos diretos para professor e '
        'funcionário do checklist);',
        'Selecione o <b>Tipo de Perfil</b>: <b>Professor</b> ou <b>Funcionário</b>;',
        'Informe o <b>E-mail</b> (será o login), o <b>Nome Completo</b> (aceita letras, números '
        'e pontuação) e a <b>Matrícula/ID</b>;',
        'Complete os dados do perfil: <b>Departamento</b> (professor) ou <b>Setor</b> e '
        '<b>Função</b> (funcionário). Para funcionários que também lecionam, marque '
        '<b>Também cadastrar como Professor</b>;',
        'Selecione as <b>Unidades</b> do usuário — o campo aceita vários vínculos de uma vez '
        '(segure Ctrl); quem tem mais de uma unidade alterna sozinho pelo botão <b>Trocar</b> '
        'no topo (seção 3.3). Escolha o <b>Papel</b> e, se necessário, os <b>Módulos '
        'Adicionais</b> (ex.: Módulo Cozinha);',
        'Defina a <b>Senha</b> inicial (mínimo de 8 caracteres, com 1 letra maiúscula e 1 '
        'número — o usuário será obrigado a trocá-la no primeiro login) e mantenha '
        '<b>Ativo</b> marcado;',
        'Clique em <b>Salvar</b>.',
    ]),
    ('passo', 'Editar, ativar/desativar, desbloquear e resetar senha'),
    ('ul', [
        '<b>Editar</b> (lápis) — ajusta dados, unidades, papel, módulos adicionais e status; o '
        '<b>Tipo de Perfil</b> também pode ser alterado (professor ↔ funcionário) — os campos '
        'de vínculo se ajustam ao novo tipo (Departamento ou Setor/Função). Para um funcionário '
        'que continua lecionando, marque <b>Também cadastrar como Professor</b>. Preenchendo '
        'uma nova senha, o usuário será obrigado a trocá-la no próximo login;',
        '<b>Ativar/Desativar</b> — alterna o acesso do usuário sem apagar seus dados (contas '
        'desativadas não conseguem entrar). Ninguém consegue desativar a própria conta;',
        '<b>Desbloquear</b> — aparece quando a conta foi bloqueada por excesso de tentativas '
        'de login; o clique zera o contador e restaura o acesso (requer a permissão de '
        'bloqueio de usuários). Contas bloqueadas exibem a situação na listagem;',
        '<b>Resetar senha</b> (chave) — gera uma senha temporária exibida uma única vez na '
        'tela: copie e entregue ao usuário, que deverá trocá-la no próximo login.',
    ]),
    ('h2', '14.3 Salas'),
    ('p', 'O cadastro de salas fica no Painel Admin (a consulta foi descrita na seção 5). Em '
          '<b>Adicionar Sala / Editar</b>:'),
    ('ul', [
        '<b>Número da Sala</b> (obrigatório), <b>Nome</b> (opcional), <b>Prédio</b>, '
        '<b>Andar</b>, <b>Capacidade</b> (obrigatória) e <b>Categoria</b> (obrigatória);',
        '<b>Número de Computadores</b> — gravado apenas quando a categoria controla '
        'computadores (laboratórios);',
        '<b>Descrição</b> e o indicador <b>Ativo</b>;',
        'O código da sala é gerado automaticamente (abreviação da categoria + número, ex.: '
        'LI306); códigos repetidos na unidade são recusados.',
    ]),
    ('p', 'Na listagem, o botão de alternância ativa/desativa a sala sem excluir o histórico de '
          'reservas.'),
    ('h2', '14.4 Categorias de sala'),
    ('p', 'As categorias definem os tipos de sala e alimentam automaticamente o totem, o painel '
          'e os filtros — criar uma categoria nova já faz ela aparecer nas telas. Campos do '
          'cadastro:'),
    ('ul', [
        '<b>Nome da Categoria</b> (obrigatório);',
        '<b>Esta categoria controla computadores</b> — habilita a contagem de PCs nas salas '
        'vinculadas;',
        '<b>Abreviação para código</b> — até 3 letras usadas no código automático das salas '
        '(ex.: LI);',
        '<b>Cor de destaque</b> e <b>Ícone</b> — identificação visual nos cartões e blocos;',
        '<b>Janela exibida no Totem</b> — “Período atual (manhã/tarde/noite)” ou “Próximos '
        '7 dias”;',
        '<b>Ativo</b> — categorias inativas deixam de aparecer nas telas.',
    ]),
    ('h2', '14.5 Cursos e disciplinas'),
    ('p', 'Cursos e disciplinas compõem a estrutura acadêmica usada nas reservas. Ambos têm '
          'cadastro com nome (obrigatório), código (obrigatório e único na unidade), descrição e '
          'indicador ativo. As listagens têm o botão <b>Mostrar/Esconder inativos</b>, como na '
          'de usuários: por padrão, só os ativos aparecem. Nas disciplinas, o campo '
          '<b>Pertence ao Curso</b> vincula a disciplina a um curso — na reserva, ao escolher o '
          'curso, apenas as disciplinas dele são ofertadas; disciplinas sem curso aparecem '
          'sempre.'),
    ('h2', '14.6 Feriados'),
    ('p', 'Feriados cadastrados bloqueiam reservas na unidade. A tela oferece dois caminhos:'),
    ('ul', [
        '<b>Importar da BrasilAPI</b> — informe o <b>Ano</b> e clique em <b>Buscar e '
        'Importar</b>: os feriados nacionais do ano são cadastrados de uma vez (o sistema '
        'informa quantos foram importados e quantos já existiam);',
        '<b>Adicionar Manualmente</b> — nome e data do feriado (municipais, estaduais ou '
        'pontuais), com o indicador <b>Ativo</b> (Bloquear Reservas).',
    ]),
    ('p', 'Na listagem, cada feriado pode ser editado ou excluído (com confirmação).'),
    ('h2', '14.7 Papéis e permissões'),
    ('p', 'Em <b>Papéis</b> estão os perfis de acesso (seção 3). Papéis do sistema podem ser '
          'inspecionados; papéis customizados podem ser criados e editados com qualquer '
          'combinação de permissões, organizadas por módulo num <b>acordeão</b> — cada módulo '
          'abre e fecha, exibe o contador de permissões selecionadas (x/y) e os módulos com '
          'permissões marcadas nascem abertos; o topo mostra o total geral com o botão '
          '<b>Limpar todas</b>. Regras de proteção:'),
    ('ul', [
        'O papel de <b>Super Administrador</b> não pode ser editado nem excluído;',
        'Um papel com usuários vinculados não pode ser excluído — migre os usuários primeiro;',
        'A permissão universal (*) é exclusiva do super administrador.',
    ]),
    ('h2', '14.8 Unidades educacionais'),
    ('p', 'Em <b>Unidades</b> ficam os campi/sedes do sistema. Cadastro: <b>Nome</b>, '
          '<b>Código Curto</b> (2 a 20 letras/números), <b>Endereço</b> e <b>Telefone</b> '
          '(opcionais) e o bloco <b>Clima no Totem</b>: use a busca de endereço para localizar a '
          'unidade e preencher automaticamente Latitude, Longitude e a cidade exibida no clima '
          '(ou digite as coordenadas manualmente).'),
    ('ul', [
        '<b>Módulos por unidade</b> — na criação, escolha se a unidade usa os módulos Cozinha e '
        'Financeiro (Reservas de Salas é sempre ativo). Depois de criada, os módulos podem ser '
        'ligados e desligados na tela da unidade; desligar o módulo Financeiro remove o acesso '
        'dos usuários à Hora Extra, ao Vale-Transporte, ao Vale Alimentação e ao '
        'Adicional Noturno;',
        '<b>Ativa</b> — unidades inativas ficam fora dos seletores e do portal;',
        '<b>Reler arquivo</b> — atualiza as unidades oficiais da instituição a partir do arquivo '
        'público de unidades (cria as ausentes e atualiza endereço e telefone).',
    ]),
    ('atencao', 'A unidade em que você está operando não pode ser desativada. Troque de unidade '
                'antes.'),
    ('h2', '14.9 Tokens da API'),
    ('p', 'Aplicativos externos (como quadros de sala na porta) consomem a API de reservas '
          '(seção 15). Em <b>Tokens da API</b>:'),
    ('ol', [
        'Clique em <b>Gerar token</b>, informe o <b>Nome/aplicativo</b> (para identificar a '
        'origem das consultas) e a <b>Validade</b> (sem expiração, 30, 60, 90, 180 dias ou '
        '1 ano);',
        'O valor completo do token é exibido uma única vez — copie na hora e entregue ao '
        'responsável pelo aplicativo (o sistema guarda apenas um resumo seguro do token);',
        'Na listagem, acompanhe o <b>Último uso</b> e a validade; <b>Revogue</b> para cortar o '
        'acesso de imediato (pode ser reativado) ou <b>Exclua</b> permanentemente.',
    ]),
    ('h2', '14.10 Notificações — aviso de sobrecarga de professor'),
    ('p', 'O cartão <b>Notificações</b> do Painel Admin abre a configuração da unidade ativa '
          'para o <b>aviso de sobrecarga de professor</b>: quando uma reserva deixa o professor '
          'com mais de 2 reservas no mesmo dia, a reserva nasce Pendente e os grupos '
          'selecionados aqui recebem um aviso na hora (seção 6.2). A página lista os '
          '<b>Grupos personalizados</b> da unidade (seção 14.11) para escolha dos '
          'destinatários — sem nenhum grupo selecionado, o aviso não é enviado a ninguém.'),
    ('p', 'Clique em <b>Salvar configurações</b> para gravar. Os avisos de atividade próxima '
          '(antecedências e destinatários) não são configurados aqui: são opt-in e ficam na '
          'própria reserva, na seção <b>Notificações</b> dos formulários de criar e editar '
          '(seção 8.2).'),
    ('h2', '14.11 Grupos de notificação'),
    ('p', 'O cartão <b>Grupos de Notificação</b> reúne as pessoas que devem ser avisadas juntas '
          '— por exemplo, a coordenação de um curso. Em <b>Novo grupo</b>, informe o <b>Nome do '
          'grupo</b> (único na unidade) e selecione os <b>Membros do grupo</b> entre os '
          'usuários ativos; <b>Salvar grupo</b> grava.'),
    ('ul', [
        'Os grupos criados aparecem na configuração do aviso de sobrecarga de professor '
        '(seção 14.10) e, nos formulários de reserva, na escolha de destinatários dos avisos '
        'de atividade próxima (seção 8.2);',
        'Excluir um grupo (com confirmação) não remove os avisos já criados, mas as '
        'configurações que o selecionam deixam de avisá-lo.',
    ]),
    ('h2', '14.12 Auditoria de segurança'),
    ('p', 'O cartão <b>Auditoria</b> (permissão própria) abre a trilha de eventos de segurança '
          'do sistema, em ordem cronológica decrescente: <b>logins e tentativas falhadas</b>, '
          'troca e reset de senha, <b>bloqueios e desbloqueios</b> de conta, criação, edição e '
          'desativação de usuários, entre outros. Cada registro mostra data e hora, o evento, '
          'quem executou (ator), sobre quem (alvo) e o endereço IP de origem.'),
    ('p', 'A consulta aceita filtros combináveis — <b>Evento</b>, busca por texto (ator ou '
          'alvo) e <b>período</b> de datas — e a listagem é paginada. A trilha é imutável: ela '
          'existe para conferência e investigação (por exemplo, verificar quem desbloqueou uma '
          'conta ou resetou uma senha), sem ações de edição ou exclusão.'),

    # ================================================================ 15
    ('h1', '15. Integração — API de reservas'),
    ('p', 'A API de reservas permite que aplicativos externos consultem a ocupação das salas. '
          'Endereços disponíveis (todos apenas de leitura):'),
    ('table',
     ['Endpoint', 'Retorna'],
     [
         ['/api/v1/reservations', 'Lista paginada de reservas, com filtros por período, '
          'situação, sala, professor, curso, disciplina e turno.'],
         ['/api/v1/reservations/{id}', 'Detalhe completo de uma reserva.'],
         ['/api/v1/rooms', 'Salas ativas da unidade (para resolver códigos de sala).'],
     ],
     [150, 333],
     'Tabela 6 — Endpoints da API de reservas.'),
    ('p', 'Dois modos de acesso:'),
    ('ul', [
        '<b>Sem token (público)</b> — retorna apenas data, horário, sala e título das reservas '
        '<b>aprovadas</b>; suficiente para quadros de porta e consultas simples;',
        '<b>Com token (Bearer)</b> — o aplicativo envia o token gerado no Painel Admin '
        '(seção 14.9) no cabeçalho da requisição e recebe <b>todos os detalhes</b>, em qualquer '
        'situação da reserva.',
    ]),
    ('p', 'Parâmetros mais usados na listagem: <b>start</b> e <b>end</b> (datas AAAA-MM-DD), '
          '<b>status</b> (approved/pending/cancelled/all), <b>classroom_code</b> (código da '
          'sala), <b>period</b> (morning/afternoon/night), <b>unity_id</b> e a paginação '
          '<b>page/per_page</b>. O limite de uso é de 120 consultas por minuto por endereço IP. '
          'A documentação completa, com exemplos, está no guia “API de Reservas” do projeto.'),

    # ================================================================ 16
    ('h1', '16. Mensagens e solução de problemas'),
    ('h2', '16.1 Mensagens mais comuns'),
    ('table',
     ['Mensagem', 'Significado e o que fazer'],
     [
         ['“E-mail ou senha inválidos.”', 'Verifique o e-mail e a senha (o e-mail é o login). '
          'Após 5 tentativas em um minuto, aguarde e tente de novo.'],
         ['“Sua conta está bloqueada por excesso de tentativas de acesso.”', 'Após 10 '
          'tentativas de senha erradas, a conta é bloqueada por segurança. Solicite o '
          'desbloqueio à administração (seção 14.2).'],
         ['“Sua conta foi desativada...”', 'A conta foi desativada por um administrador. '
          'Contate a administração.'],
         ['“Reservas não podem ser agendadas aos domingos.”', 'Escolha outro dia para a '
          'reserva.'],
         ['“Reservas não podem ser agendadas em feriados.”', 'A data escolhida é feriado '
          'cadastrado da unidade. Escolha outro dia.'],
         ['“Aos sábados, as reservas são permitidas apenas pela manhã e tarde (até 18:00).”',
          'Ajuste os horários para terminar até as 18h.'],
         ['“Conflito de sala com ...”', 'Já existe reserva aprovada nesta sala e horário. '
          'Escolha outro horário ou outra sala.'],
         ['“Reserva criada como PENDENTE devido a conflito de professor.”', 'O professor já está '
          'alocado em outra sala no mesmo horário. A reserva aguarda análise do administrador.'],
         ['“Não é possível aprovar sem confirmação: o docente já possui...”', 'Na aprovação, o '
          'professor tem outra reserva aprovada sobreposta (outra sala). O detalhe da reserva '
          'avisa sobre a sobreposição: clique em Aprovar Reserva e confirme para aprovar mesmo '
          'assim — é uma decisão da gestão; sem a confirmação, a reserva permanece pendente.'],
         ['“Sua reserva será criada como PENDENTE...” (perfil Professor)', 'Reservas do papel '
          'Professor nascem Pendentes para aprovação da gestão, mesmo sem conflito '
          '(seção 6.2).'],
         ['“Reservas passadas não podem ser editadas/canceladas/excluídas.”', 'Reservas com '
          'data anterior a hoje são registro histórico, sem alteração.'],
         ['“O intervalo da repetição é limitado a 180 dias.”', 'Crie a série em trechos '
          'menores, de até 180 dias.'],
         ['“Apenas reservas aprovadas e futuras podem ter notificações.”', 'O botão de avisos '
          'do detalhe só existe para reservas aprovadas com data de hoje em diante.'],
         ['“O modelo suporta 72 linhas...” (Vale-Transporte)', 'A planilha exportada atingiu o '
          'limite do modelo; divida a exportação por grupos.'],
         ['“O token de segurança (CSRF) expirou.”', 'A tela ficou aberta por muito tempo. '
          'Atualize a página (F5) e refaça a operação.'],
     ],
     [205, 278],
     'Tabela 7 — Mensagens frequentes do sistema e providências.'),
    ('h2', '16.2 Perguntas frequentes'),
    ('ul', [
        '<b>Minha reserva não aparece no totem, no portal nem no calendário público. Por quê?</b>',
        'Apenas reservas aprovadas são exibidas publicamente. Verifique se a reserva está '
        'pendente ou cancelada;',
        '<b>Por que minha reserva ficou pendente se a sala estava livre?</b>',
        'Três motivos possíveis: o professor selecionado já tem outra reserva no mesmo '
        'horário, o professor já atingiu o limite diário de reservas, ou a reserva foi criada '
        'por um perfil Professor — cujas reservas nascem Pendentes para aprovação da gestão '
        '(seção 6.2). A análise fica com quem tem permissão de aprovação: Gestor e '
        'Administrador enxergam e aprovam qualquer pendência; o Analista também tem a '
        'permissão, mas só vê e aprova as reservas em que é criador ou professor designado; o '
        'Super Administrador também vê e aprova qualquer pendência da unidade ativa;',
        '<b>Minha reserva pendente virou Cancelada sozinha. O que aconteceu?</b>',
        'Cancelamento automático: a pendência que não é aprovada até 1 hora antes do início é '
        'cancelada pelo servidor e o criador recebe o aviso com o motivo (seção 6.2);',
        '<b>Posso editar uma reserva de outro usuário?</b>',
        'Somente perfis com permissão global de edição (Gestor, Administrador). Professores e '
        'assistentes editam apenas as próprias reservas;',
        '<b>Cadastrei uma sala nova e ela não aparece no totem.</b>',
        'O totem mostra apenas categorias com atividade no recorte configurado. Confira se a '
        'sala está ativa, se a categoria está ativa e se existe reserva aprovada no período;',
        '<b>Esqueci a senha. Existe e-mail de recuperação?</b>',
        'Não há recuperação automática: solicite o reset de senha a um administrador '
        '(seções 2.3 e 14.2);',
        '<b>Minha conta está bloqueada. E agora?</b>',
        'O bloqueio acontece após 10 tentativas de senha erradas — os dados não são afetados. '
        'Contas comuns: um administrador desbloqueia na tela de usuários (seção 14.2) em '
        'segundos. Exceção: o painel não desbloqueia o Super Administrador — nesse caso, quem '
        'tem acesso ao servidor, no diretório do projeto e com a virtualenv ativa, roda '
        '<b>venv/bin/flask --app run unlock-user usuario@instituicao.edu.br</b> '
        '(e-mail da conta bloqueada) na CLI;',
        '<b>Não recebi aviso de uma reserva que está próxima. Por quê?</b>',
        'Os avisos são opt-in por reserva: alguém com acesso a ela precisa ter ativado as '
        'notificações e escolhido marcos e destinatários na seção <b>Notificações</b> do '
        'formulário (seção 8.2) — quem não foi selecionado, não é avisado;',
        '<b>O menu Financeiro, RH ou Cozinha desapareceu.</b>',
        'Os módulos podem ter sido desligados para a sua unidade (seção 14.8). Contate o '
        'administrador;',
        '<b>Quem pode alternar de unidade?</b>',
        'Qualquer usuário vinculado a mais de uma unidade alterna sozinho pelo botão '
        '<b>Trocar</b>, no topo; super administradores alternam entre todas as unidades. Veja a '
        'seção 3.3.',
    ]),
]


# ---------------------------------------------------------------------- main

def gerar(caminho):
    _registrar_fontes()
    s = _estilos()
    doc = DocManual(
        os.path.abspath(caminho), pagesize=A4,
        leftMargin=MARGEM, rightMargin=MARGEM, topMargin=64, bottomMargin=64,
        title='SIGerE — Manual do Usuário', author='SIGerE',
        subject=f'Manual do usuário v{VERSAO}',
    )
    doc.multiBuild(montar_story(BLOCOS, s), onFirstPage=_capa, onLaterPages=_pagina_comum)
    return caminho


if __name__ == '__main__':
    saida = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__),
                                                               'manual-do-usuario.pdf')
    gerar(saida)
    print('OK:', os.path.abspath(saida))
