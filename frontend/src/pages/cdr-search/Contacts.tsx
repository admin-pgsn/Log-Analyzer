import { useEffect } from 'react'
import { useLocation } from 'react-router'
import CommonContacts from './CommonContacts'
import { PageHeader } from '../../components/cdr-search/Common'
import TopContacts from './TopContacts'

/** One page, two analyses: who a number talks to most, and which contacts several numbers share. */
export default function Contacts() {
  const { hash } = useLocation()
  useEffect(() => { if (hash) document.getElementById(hash.slice(1))?.scrollIntoView?.() }, [hash])
  return (
    <div className="stack">
      <PageHeader title="Contacts" description="Who a number talks to most, and which contacts several numbers share." />
      <section id="top" aria-labelledby="contacts-top" className="page-section">
        <h2 id="contacts-top" className="section-title">Most frequent contacts</h2>
        <p className="muted small">The contacts of one number, or the most active numbers in the case.</p>
        <TopContacts embedded />
      </section>
      <section id="common" aria-labelledby="contacts-common" className="page-section">
        <h2 id="contacts-common" className="section-title">Common contacts</h2>
        <p className="muted small">Compare two to ten numbers and find the contacts they share.</p>
        <CommonContacts embedded />
      </section>
    </div>
  )
}
