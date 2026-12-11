export function mapReleaseSections(sections, products, platforms, choices) {
  return sections.map(section => {
    const matching = products.filter(product =>
      !section.platform || !platforms[product] || platforms[product] === section.platform)
    const available = matching.filter(product => !section.archived.includes(product))
    const automatic = matching.length === 1 && available.length === 1 &&
      section.platform && platforms[available[0]] === section.platform
    const assigned = automatic ? available : (choices[section.key] || []).filter(p => available.includes(p))
    return { ...section, available, assigned, manual: available.length > 0 && !automatic }
  })
}

export function productReleaseContent(sections, product) {
  return sections.filter(section => section.assigned.includes(product)).map(section =>
    (section.platform ? '【' + section.platform + '】' : '') + section.text
  ).join('\n\n')
}
