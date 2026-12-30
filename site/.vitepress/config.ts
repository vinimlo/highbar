import { defineConfig, type HeadConfig } from 'vitepress'

const description =
  'Evals for AI agents that behave like tests: check the tool calls of the agent you ship, with a YAML spec and a CI exit code.'

// Where GitHub Pages serves the site. It ends in the base below, with its slash: the
// sitemap resolves each page against it, and without the slash the base would be lost.
const address = 'https://vinimlo.github.io/highbar/'

export default defineConfig({
  title: 'highbar',
  description,
  base: '/highbar/',
  sitemap: { hostname: address },

  // Each page's own address, title and description. They are set here, the home page's
  // too, and not in `head`: VitePress never takes a tag of `head` off the page, so it
  // would stay next to the page's own when a reader moves on from the home page.
  transformPageData(pageData) {
    const home = pageData.relativePath === 'index.md'
    // The same address as in the sitemap: the server answers with and without .html.
    const path = home ? '' : pageData.relativePath.replace(/\.md$/, '.html')
    const title = home ? 'highbar: evals for AI agents that behave like tests' : `${pageData.title} | highbar`
    const head: HeadConfig[] = [
      ['link', { rel: 'canonical', href: address + path }],
      ['meta', { property: 'og:title', content: title }],
      ['meta', { property: 'og:description', content: pageData.description || description }],
    ]
    pageData.frontmatter.head = [...(pageData.frontmatter.head ?? []), ...head]
  },

  themeConfig: {
    nav: [
      { text: 'Guide', link: '/getting-started/introduction' },
      { text: 'Reference', link: '/reference/spec-format' },
      { text: 'Comparison', link: '/comparison' },
    ],

    sidebar: [
      {
        text: 'Getting started',
        items: [
          { text: 'Introduction', link: '/getting-started/introduction' },
          { text: 'Quick start', link: '/getting-started/quickstart' },
          { text: 'Core concepts', link: '/getting-started/concepts' },
        ],
      },
      {
        text: 'Guides',
        items: [
          { text: 'Writing specs', link: '/guides/writing-specs' },
          { text: 'Connecting your agent', link: '/guides/connecting-your-agent' },
          { text: 'Attach mode and sessions', link: '/guides/attach-mode' },
          { text: 'OpenTelemetry traces', link: '/guides/opentelemetry' },
          { text: 'Assertions', link: '/guides/assertions' },
          { text: 'Multi-turn tests', link: '/guides/multi-turn' },
          { text: 'Guardrails', link: '/guides/guardrails' },
          { text: 'Variations', link: '/guides/variations' },
          { text: 'Repetition and CI gates', link: '/guides/repetition' },
          { text: 'Comparing two configurations', link: '/guides/comparing' },
          { text: 'Exporting results', link: '/guides/exporting-results' },
          { text: 'Troubleshooting', link: '/guides/troubleshooting' },
        ],
      },
      {
        text: 'Reference',
        items: [
          { text: 'CLI', link: '/reference/cli' },
          { text: 'Spec format', link: '/reference/spec-format' },
          { text: 'Report', link: '/reference/report' },
          { text: 'Trace contract v1', link: '/reference/trace-contract' },
          { text: 'Python SDK', link: '/reference/python-sdk' },
          { text: 'Python API', link: '/reference/python-api' },
        ],
      },
      {
        text: 'Examples',
        items: [
          { text: 'Quickstart agent', link: '/examples/quickstart' },
          { text: 'OpenAI-compatible agent', link: '/examples/openai-agent' },
          { text: 'Prompt loop', link: '/examples/prompt-loop' },
        ],
      },
      {
        items: [
          { text: 'Comparison', link: '/comparison' },
          { text: 'Roadmap', link: '/roadmap' },
        ],
      },
    ],

    socialLinks: [{ icon: 'github', link: 'https://github.com/vinimlo/highbar' }],

    footer: {
      message: 'Released under the MIT License.',
      copyright: 'Copyright 2026 highbar contributors',
    },

    search: {
      provider: 'local',
    },

    editLink: {
      pattern: 'https://github.com/vinimlo/highbar/edit/main/site/:path',
      text: 'Edit this page on GitHub',
    },
  },
})
